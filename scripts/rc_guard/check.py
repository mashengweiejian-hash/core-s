"""G5 preflight tests. All batches and all faults below are synthetic and disposable."""
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import control
import watch

HERE = Path(__file__).resolve()
PY = (sys.executable, "-B", "-u")


def rejects(func, error=ValueError):
    try:
        func()
    except error:
        return
    raise AssertionError("unexpected acceptance")


def prep(tmp):
    sdk = tmp / "sdk"
    sdk.mkdir(mode=0o700)
    scratch = tmp / "scratch"
    scratch.mkdir(mode=0o700)
    output = tmp / "empty"
    for path in (sdk / "manifest", tmp / "cache"):
        path.write_bytes(b"pinned")
    pins = {k: (p, control.digest(p)) for k, p in
            (("tool", Path(sys.executable).resolve()), ("offline", tmp / "cache"),
             ("sdk", sdk / "manifest"))}

    def check(receipt=output / "result.json", work=scratch):
        return control.preflight(output, work, receipt, sdk, pins)

    identity = check()
    assert not output.exists() and not list(scratch.iterdir())
    rejects(lambda: check(receipt=tmp / "result.json"))
    rejects(lambda: check(work=scratch / ".." / "scratch"))
    output.mkdir()
    rejects(check)
    output.rmdir()
    for name, (path, expected) in list(pins.items()):
        pins[name] = (path, "0" * 64)
        rejects(check)
        pins[name] = (path, expected)
    if os.name == "nt":
        # Windows directory read-only attribute is not an ACL.
        with patch.object(os, "access", return_value=False):
            rejects(check)
    else:
        scratch.chmod(0o500)
        try:
            rejects(check)
        finally:
            scratch.chmod(0o700)
    assert check() == identity

    for variant in ("flat", "grouped"):
        profile = tmp / variant
        build = profile / "build"
        binary = profile / "bin"
        out = build / "pkg-hash" / "out" if variant == "flat" else build / "pkg" / "hash" / "out"
        out.mkdir(parents=True)
        binary.write_bytes(b"bin")
        (out / "marker").write_text("fixture")
        events = [dict(reason="compiler-artifact", package_id="p", executable=str(binary),
                       target=dict(name="entry", kind=["bin"])),
                  dict(reason="build-script-executed", package_id="p", out_dir=str(out))]
        assert control.artifact(events, "p", "entry", profile) == binary
        assert control.artifact(events, "p", "entry", profile, leaf="marker") == out / "marker"
        rejects(lambda: control.artifact(events * 2, "p", "entry", profile))
        rejects(lambda: control.artifact(events, "foreign", "entry", profile))
        rejects(lambda: control.artifact(events, "p", "entry", profile, leaf="../marker"))
        rejects(lambda: control.artifact(events, "p", "entry", sdk))
    return identity


def fixture(tmp):
    repo = tmp / "repo"
    repo.mkdir()
    control.git(repo, "init", "-q")
    for i in range(2):
        (repo / "tracked").write_text(str(i))
        control.git(repo, "add", "tracked")
        control.git(repo, "commit", "-qm", "synthetic")
    git = repo / ".git"
    assert not (git / "objects/maintenance.lock").exists()
    (repo / "untracked").write_bytes(b"old")
    (repo / "discard").write_bytes(b"gone")
    result = sp.CompletedProcess([], 2)
    assert control.observe(repo, lambda: result) is result

    def touch():
        (git / "created").touch()
        (repo / "discard").unlink()
        (repo / "untracked").write_bytes(b"new")
        ts = (git / "HEAD").stat().st_mtime_ns - 2_000_000_000
        os.utime(git / "HEAD", ns=(ts, ts))
        return result

    try:
        control.observe(repo, touch)
    except AssertionError as exc:
        assert "returncode=2" in str(exc)
        assert json.loads(str(exc).split("returncode=2 ", 1)[1]) == {
            "added": [".git/created"], "removed": ["discard"], "mtime_only": [".git/HEAD"],
            "content": ["untracked"]}
    else:
        raise AssertionError("mutation not detected")


def silence(tmp):
    folder = tmp / "silence"
    folder.mkdir()
    owner = os.getpid()
    other = owner + 10
    rows = [(owner, 1, 55), (owner + 1, owner, 90), (owner + 2, owner + 1, 20),
            (other, 1, 0)]
    active = rows + [(other + 1, other, 0.1)]
    assert control.busy(rows, owner) == 0 and control.busy(active, owner) == 1
    assert control.busy(active, owner, lambda _: [owner, other]) == 1
    samples = iter([rows, rows, active, rows, rows, None, rows, rows, rows])

    def sample(limit):
        item = next(samples)
        if item is None:
            raise OSError("sensitive-value")
        return item

    control.quiet(folder, "arbitrary", lambda: None, sample=lambda _: active)
    control.quiet(folder, "cost", lambda: None, sample=sample, sleep=lambda _: None)
    data = (folder / "quiet.jsonl").read_text()
    assert "sensitive" not in data
    assert [json.loads(line)["steady"] for line in data.splitlines()] == [0, 1, 2, 0, 1, 2, 0, 1, 2, 3]
    now = [0]

    def late(_):
        now[0] = 1200
        return rows

    rejects(lambda: control.quiet(folder, "cost", lambda: None, clock=lambda: now[0],
                                  sample=late), TimeoutError)
    assert not control.stop(folder, "matrix", "late")
    assert (folder / "STOP").read_text().strip() == "HOLD cost-wait timeout"
    assert json.loads((folder / "quiet.jsonl").read_text().splitlines()[-1]) == {
        "event": "cost-wait", "timeout": True}


def adapter(mode, root, host):
    """A trusted, deliberately faulty endpoint. Wait for admission before spawning."""
    handshake = sys.stdin.buffer.readline()
    assert handshake.startswith(b"GO ")
    key = handshake[3:]

    def emit(prefix):
        sys.stdout.buffer.write(prefix + key)
        sys.stdout.buffer.flush()

    if mode == "success":
        emit(b"BEAT ")
        emit(b"EXIT 0 ")
        return
    # This real grandchild must be reaped even when the worker is forcibly lost.
    child = sp.Popen([*PY, "-c", "import time; time.sleep(60)"], stdin=sp.DEVNULL,
                     stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    emit(b"BEAT ")
    if mode == "nonzero":
        sys.exit(19)
    if mode == "killed":
        os.kill(os.getpid(), 137 if os.name == "nt" else signal.SIGKILL)
    if mode == "missing-receipt":
        return
    if mode == "protocol":
        # Force cancellation with a live, admitted worker whose command
        # pipe is already closed. Its grandchild must still be drained.
        os.close(0)
        print("sensitive-value", flush=True)
        time.sleep(.5)
        return
    if mode == "stream":
        os.close(1)
        time.sleep(30)
        return
    if mode == "heartbeat":
        time.sleep(30)
        return

    def pulse():
        while True:
            time.sleep(.1)
            emit(b"BEAT ")

    threading.Thread(target=pulse, daemon=True).start()
    # A peer cannot report cancellation before the original STOP is visible.
    if sys.stdin.buffer.readline() == b"STOP\n":
        assert (root / "STOP").read_text().startswith("HOLD ")
        with (root / ("ack-" + host)).open("x") as out:
            print("STOP received", file=out)
        # Deliberately leave a descendant and send a late success.
        emit(b"EXIT 0 ")
    else:
        child.terminate()
        child.wait(timeout=2)
        sys.exit(20)


def pair(tmp, identity, index, failure, host, *, cleanup=False):
    root = tmp / ("run-" + str(index))
    signals = ("INT", "TERM", "HUP")
    other = "mac" if host == "linux" else "linux"

    def make(label, mode):
        return watch.Stage(label, "sample", (*PY, str(HERE), "--adapter", mode, str(root), label),
                           4 if mode == "timeout" else 16, 3 if mode == "heartbeat" else 12)

    def inject(interrupt):
        if failure in signals:
            if os.name == "nt":
                interrupt(failure)  # Equivalent translated notification on Windows.
            else:
                os.kill(os.getpid(), getattr(signal, "SIG" + failure))

    stages = [make(host, "idle" if failure in signals else failure),
              make(other, "success" if failure == "success" else "idle")]
    drain = watch.Peer.drain

    def faulty(peer, failed):
        drain(peer, failed)
        if cleanup and peer.stage.host == host:
            raise OSError("sensitive-value")

    with patch.object(watch.Peer, "drain", faulty):
        summary = watch.watch(root, identity, stages, on_ready=inject)
    assert len(summary["peers"]) == 2 and all(p["drained"] for p in summary["peers"])
    assert summary["cleanup_errors"] == ([host] if cleanup else [])
    assert summary == json.loads((root / "result.json").read_text())
    assert "sensitive-value" not in json.dumps(summary) and str(tmp) not in json.dumps(summary)
    if failure == "success":
        assert summary["verdict"] == "complete" and not (root / "STOP").exists()
        assert all(p["receipt"] and p["heartbeats"] and p["exit"] == 0 for p in summary["peers"])
    else:
        assert summary["verdict"] == "HOLD" and summary["reason"] == failure, (
            failure, summary.get("reason"), [p["exit"] for p in summary["peers"]])
        phase = "watchdog" if failure in signals else host + "-sample"
        assert (root / "STOP").read_text().strip() == f"HOLD {phase} {failure}"
        assert (root / ("ack-" + other)).is_file()
        assert not control.stop(root, "late", "success")
        summary["manifest"] = control.verify_hold(root)
    rejects(lambda: watch.watch(root, identity, stages), FileExistsError)
    return summary


def main():
    if not __debug__:
        raise RuntimeError("requires Python assertions")
    with tempfile.TemporaryDirectory(prefix="g5-synthetic-") as t:
        tmp = Path(t).resolve()
        identity = prep(tmp)
        fixture(tmp)
        silence(tmp)
        scenarios = ["success", "nonzero", "timeout", "stream", "heartbeat", "killed",
                     "missing-receipt", "protocol", "INT", "TERM", "HUP", "nonzero"]
        evidence = []
        for index, case in enumerate(scenarios):
            host = "linux" if index % 2 and index != 11 else "mac"
            print("G5 control", index, case, host, flush=True)
            evidence.append(pair(tmp, identity, index, case, host, cleanup=index == 11))
        result = dict(synthetic=True, platform=sys.platform, preflight=True, git_diff_kinds=4,
                      cost_wait_seconds_simulated=1200, quiet_required=3,
                      signals="translated" if os.name == "nt" else "native",
                      cohorts=evidence)
        if os.environ.get("CORE_G5_OUT"):
            with (Path(os.environ["CORE_G5_OUT"]) / "rc-guard.json").open("x") as out:
                json.dump(result, out, sort_keys=True, indent=2)
        print("G5 simulated only: preflight, 4 Git differences, bounded quiet,",
              len(evidence), "cohorts, 11 HOLD, no active descendants")


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--adapter"]:
            adapter(sys.argv[2], Path(sys.argv[3]), sys.argv[4])
        else:
            main()
    except Exception as exc:
        trace = exc.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        print("G5 control failure", type(exc).__name__, trace.tb_frame.f_code.co_name,
              trace.tb_lineno, file=sys.stderr)
        raise SystemExit(1) from None
