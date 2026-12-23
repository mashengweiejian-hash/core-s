"""Single-host fail-stop batch. Each directory gets exactly one dispatch run."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def stop_group(proc, record):
    if os.name != "nt":
        from owned_group import stop
        stop(proc, record)
        return
    if proc.poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    proc.wait(timeout=3)
    record("child-exit", child_exit=proc.returncode)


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

    def cleanup(step, **facts):
        with (directory / "cleanup.jsonl").open("a", encoding="utf-8") as f:
            print(json.dumps(dict(step=step, at=time.time(), **facts)), file=f)
            f.flush()
            os.fsync(f.fileno())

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
                        journal(name, state="failed", child_exit=p.returncode)
                        raise ChildProcessError(f"{name} exit {p.returncode}")
                except BaseException:
                    # Keep cancellation and teardown errors in separate ledgers.
                    # A nested dispatcher owns and reaps its own children.
                    try:
                        stop_group(p, cleanup)
                    except BaseException as problem:
                        try:
                            import traceback
                            trace = traceback.extract_tb(problem.__traceback__)[-1]
                            cleanup("error", error=type(problem).__name__,
                                    function=trace.name, line=trace.lineno,
                                    errno=getattr(problem, "errno", None))
                        except OSError:
                            print("cleanup journal unavailable", file=sys.stderr)
                    raise
            journal(name, state="passed", seconds=round(time.monotonic()-start, 3))
    except BaseException as exc:
        journal("HOLD", error=type(exc).__name__,
                exit=exc.code if isinstance(exc, SystemExit) else None)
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
        assert [json.loads(row)["phase"] for row in events] == ["intentional", "intentional", "HOLD"]
        assert json.loads(events[1])["child_exit"] == 13
        assert not (d/".core-m3-active").exists()


if __name__ == "__main__":
    interlock_test()
