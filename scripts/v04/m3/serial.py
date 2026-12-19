"""Single-host fail-stop batch. Each directory gets exactly one dispatch run."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def stop_group(proc):
    if os.name == "nt":
        if proc.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            # Let nested dispatchers terminate their own process groups.
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait()


def dispatch(directory, jobs, cwd, env=None, stopped=lambda: False):
    # Exclusive host lease. Never remove someone else's lease if mkdir fails.
    directory = directory.resolve()
    directory.mkdir(mode=0o700)
    lease = directory.parent / ".core-m3-active"
    lease.mkdir(mode=0o700)
    def journal(name, **event):
        with (directory / "phases.jsonl").open("a", encoding="utf-8") as f:
            print(json.dumps(dict(phase=name, at=time.time(), **event)), file=f)
            f.flush()
            os.fsync(f.fileno())
        print(name, event, flush=True)

    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        for name, command in jobs:
            if stopped():
                raise InterruptedError("external stop")
            start = time.monotonic()
            journal(name, state="running")
            with (directory / (name + ".log")).open("xb") as log:
                p = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt')
                try:
                    while p.poll() is None:
                        if stopped():
                            raise InterruptedError("external stop")
                        try:
                            p.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            pass
                    if p.returncode:
                        raise ChildProcessError(f"{name} exit {p.returncode}")
                except BaseException:
                    stop_group(p)
                    raise
            journal(name, state="passed", seconds=round(time.monotonic()-start, 3))
    except BaseException as exc:
        journal("HOLD", error=type(exc).__name__)
        raise
    else:
        journal("complete", state="passed")
    finally:
        signal.signal(signal.SIGTERM, previous)
        lease.rmdir()


def interlock_test():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        def tasks():
            yield "intentional", [sys.executable, "-c", "raise SystemExit(13)"]
            raise AssertionError("a failed job must stop even the generation of later jobs")
        try:
            dispatch(d/"batch", tasks(), d)
        except ChildProcessError:
            pass
        else:
            raise AssertionError("unexpected success")
        events = (d/"batch/phases.jsonl").read_text().splitlines()
        assert [json.loads(row)["phase"] for row in events] == ["intentional", "HOLD"]
        assert not (d/".core-m3-active").exists()


if __name__ == "__main__":
    interlock_test()
