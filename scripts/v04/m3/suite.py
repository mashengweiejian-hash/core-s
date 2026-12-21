"""M3.2 native acceptance. No model service, registry token or upload stage."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys

from client import prepare
from serial import dispatch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def jobs(work, cli, client, revision):
    py = [sys.executable, "-Bu"]
    yield "interlock", [*py, HERE/"serial.py"]
    if os.name != "nt":
        yield "cancel", [*py, HERE/"stop_tests.py"]
    yield "cargo-observer", ["rustfmt", "--edition", "2021", "--check", HERE/"observe.rs", HERE/"raw_frames.rs"]
    yield "install", [*py, HERE/"dist.py", work/"dist", cli, client, revision]
    yield "rollback", [*py, HERE/"negative.py", work/"dist"]
    yield "registry", [*py, HERE/"registry.py", work/"reg"]
    for name in ("duplicate_keys", "replay_coverage", "replay_receipt", "pairs", "causes", "views", "broker", "clean_preview", "preview_binding", "breakdown"):
        args = ["soft"] if name == "views" else []
        yield name, [*py, HERE/(name + ".py"), work/name, cli, *args]


def run(work, cli, *source):
    assert __debug__ and os.environ["CARGO_NET_OFFLINE"] == "true"
    assert not source or len(source) == 1
    work.mkdir(mode=0o700)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    before = hashlib.sha256(cli.read_bytes()).hexdigest()
    print(revision, before, flush=True)
    client = prepare(work/"client", *source)
    try:
        dispatch(work/"log", jobs(work, cli, client, revision), ROOT)
    except ChildProcessError:
        # Keep raw logs and paths local. Emit just the failing check and line.
        import re
        for log in sorted((work/"log").glob("*.log")):
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                match=re.search(r'File ".*[/\\]([a-z_]+[.]py)", line (\d+)',line)
                if match: print(log.stem, *match.groups(), flush=True)
        raise
    assert hashlib.sha256(cli.read_bytes()).hexdigest() == before
    print("M3 native receipt", before)


if __name__ == "__main__":
    run(*(Path(p).resolve() for p in sys.argv[1:]))
