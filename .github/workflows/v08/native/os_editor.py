"""Run the unmodified G4 driver once, off a byte-checked copy of the G0 VSIX."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess as sp
import sys
import tempfile
import time
import traceback

MAC = sys.platform == "darwin"
NAME = "core-s-0.7.0.vsix"
PIN = "7270d44c2cd1f162fe7d3cc9ef7f7260137b842603c83abb613c3cd0b9c3aff7"
PHASES = ("restricted", "edit", "reload", "mismatch", "incompatible", "disabled", "removed")
EXITS = tuple(k for k in PHASES if k != "reload")
EVENTS = (
    "restricted:RESTRICTED grant:STALE draft:DRAFT saved:CONDITIONAL draft:DRAFT "
    "removed:REJECT shortest:REJECT draft:DRAFT saved:CONDITIONAL grant:STALE "
    "draft:DRAFT removed:REJECT shortest:REJECT draft:DRAFT saved:CONDITIONAL grant:STALE "
    "display-denied:RESTRICTED grant:STALE grant:STALE draft:DRAFT removed:REJECT shortest:REJECT "
    "draft:DRAFT saved:CONDITIONAL revoked:RESTRICTED mismatch:RESTRICTED incompatible:INCOMPATIBLE "
    "disabled:DISABLED removed:REMOVED"
).split()


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def put(dst, obj):
    with dst.open("xb") as f:
        f.write(json.dumps(obj, sort_keys=True, indent=2, allow_nan=False).encode() + b"\n")


def scoped_apps(folder):
    # Never persist command lines. Only consider the random, owner-only
    # sandbox of THIS run. An unrelated GUI must never receive a signal.
    raw = sp.check_output(["ps", "-axww", "-o", "pid=,uid=,stat=,command="], timeout=5)
    result = {}
    for line in raw.splitlines():
        if os.fsencode(folder) + b"/g4-" not in line:
            continue
        pid, uid, status, _ = line.split(None, 3)
        pid = int(pid)
        if int(uid) != os.getuid() or pid <= 1 or status.startswith(b"Z"):
            continue
        try:
            session = os.getsid(pid)
            if session != os.getsid(0):
                result[pid] = session
        except ProcessLookupError:
            pass
    return result


def cleanup(folder):
    # Failure-only. Recheck private marker, uid and session before each kill.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid, session in scoped_apps(folder).items():
            try:
                if scoped_apps(folder).get(pid) == session and os.getsid(pid) == session:
                    os.kill(pid, sig)
            except ProcessLookupError:
                pass
        until = time.monotonic() + 2
        while scoped_apps(folder) and time.monotonic() < until:
            time.sleep(.08)
        if not scoped_apps(folder):
            return
    raise ValueError("editor descendants after failed stage")


def run_driver(out, env, tmp):
    abort = []
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda sig, frame: abort.append(sig))
    command = [sys.executable, "-Bu", "scripts/check_os.py", out]
    if sys.platform == "linux":
        command[:0] = ["xvfb-run", "-a"]
    first = time.monotonic()
    with (out / "driver.log").open("xb") as fd:
        proc = sp.Popen(command, env=env, stdout=fd, stderr=sp.STDOUT, stdin=sp.DEVNULL)
        try:
            while proc.poll() is None:
                if abort or time.monotonic() - first >= 1400:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                    break
                time.sleep(.15)
        finally:
            # The command's own sampler and observer are authoritative.
            # Also check isolated Mac sessions which outlive a lost driver.
            live = [len(scoped_apps(tmp)) for _ in range(3)] if tmp else []
            if tmp and any(live):
                cleanup(tmp)
    info = (out / "driver.log").read_text(encoding="utf-8", errors="replace")
    for line in info.splitlines():
        if line.startswith("G4 monitor failure "):
            detail = json.loads(line.removeprefix("G4 monitor failure "))
            put(out / "first-monitor-error.json", detail)
            print("G4 monitor failure", json.dumps(detail, sort_keys=True), flush=True)
            break
    failures = [line for line in info.splitlines()
                if re.fullmatch(r"G4 failed [A-Za-z0-9.: _-]{1,350}", line)]
    if failures:
        print(failures[-1], flush=True)
    elapsed = round(time.monotonic() - first, 3)
    put(out / "driver.json", dict(exit=proc.returncode, signals=abort, seconds=elapsed,
                                  mac_residuals=live, digest=sha(out / "driver.log")))
    require(not abort and elapsed < 1400 and proc.returncode == 0 and not any(live)
            and not (out / "first-monitor-error.json").exists(), "editor stage failed")


def attest(out, binary, pin):
    doc = json.loads((out / "receipt.json").read_bytes())
    require(doc["host"] == sys.platform and doc["editor"] == pin["name"] == "1.151.1"
            and doc["commit"] == pin["version"] and doc["editor_sha256"] == pin["sha256hash"]
            and doc["cli_sha256"] == binary and doc["vsix"] == PIN, "driver binding")
    require(doc["unauthorized_writes"] == doc["untrusted_launches"] == 0
            and doc["incompatible_launches"] == 1
            and len(doc["exits"]) == 6, "trust or controls")
    require(tuple(d["phase"] for d in doc["phases"]) == PHASES
            and all(d["ok"] and d["version"] == pin["name"] and d["trusted"] == (i != 0)
                    for i, d in enumerate(doc["phases"])), "phase receipts")
    events = [e["step"] + ":" + e["status"] for d in doc["phases"] for e in d["events"]]
    require(events == EVENTS, "editor event order")
    require(tuple(e["phase"] for e in doc["exits"]) == EXITS, "quit order")
    for e in doc["exits"]:
        life = json.loads((out / ("exit-" + e["phase"] + ".json")).read_bytes())
        require(life["phase"] == e["phase"] and life["timeout"] is False
                and life["deadline"] == (345 if e["phase"] == "edit" else 95)
                and e["exit"] == life["exit"] == e["remaining"] == 0
                and e["samples"] >= life["samples"] > 0 and e["clear_samples"] == 3, "natural exit")


def execute(args):
    out = args.out.resolve()
    cli = args.cli.resolve(strict=True)
    binary = sha(cli)
    vsix = args.vsix
    require(__debug__ and not os.getenv("PYTHONOPTIMIZE"), "assertions required")
    require(not out.is_relative_to(Path.cwd().resolve()) and not os.path.lexists(out), "new output")
    require(vsix.name == NAME and not vsix.is_symlink() and sha(vsix) == PIN
            and (vsix.parent / "SHA256SUMS").read_text().split() == [PIN, NAME], "G0 VSIX")
    out.mkdir(mode=0o700)
    for name in (NAME, "SHA256SUMS"):
        with (out / name).open("xb") as f:
            f.write((vsix.parent / name).read_bytes())
    env = {k: v for k, v in os.environ.items()
           if not any(word in k.upper() for word in
                      ("TOKEN", "SECRET", "PASSWORD", "COOKIE", "AUTH", "KEY", "CREDENTIAL"))}
    env.pop("CARGO_TARGET_DIR", None)
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", CARGO_NET_OFFLINE="true",
               PATH=str(cli.parent) + os.pathsep + os.environ["PATH"])
    require(cli.samefile(shutil.which("cargo-core", path=env["PATH"])), "CLI resolution")
    index = {"darwin": "darwin-arm64", "linux": "linux-x64", "win32": "win32-x64-archive"}
    pin = json.loads(Path("scripts/vscode/editor.json").read_bytes())[index[sys.platform]]
    tmp = None
    if MAC:
        archive = Path(env["CORE_G4_DARWIN_ARCHIVE"])
        require(not archive.is_symlink() and sha(archive) == pin["sha256hash"], "Mac desktop archive")
        require(env.get("MAC_DEV_QUEUE") == "1", "Mac host queue")
        profile = Path.home() / "Library/Application Support/Code"
        def mark():
            files=[profile,profile/"User",profile/"User/settings.json",profile/"User/keybindings.json",
                   Path.home()/".vscode/extensions",Path.home()/".vscode/extensions/extensions.json"]
            return [(p.lstat().st_ino,p.lstat().st_ctime_ns,p.lstat().st_mtime_ns)
                    if os.path.lexists(p) else None for p in files]
        existing = mark()
        # CoreFoundation may leave additional per-process files next to the profile.
        # Use a fresh, owned directory so its descendants can be reclaimed safely.
        scratch = tempfile.TemporaryDirectory(prefix="mac-dev-g4-", dir="/private/tmp")
        tmp = Path(scratch.name)
        require(tmp.resolve() == tmp and tmp.stat().st_dev == Path.cwd().stat().st_dev
                and stat.S_IMODE(tmp.stat().st_mode) == 0o700 and not scoped_apps(tmp), "isolated scratch")
        for k in ("TMPDIR", "RUNNER_TEMP", "TEMP", "TMP"):
            env[k] = str(tmp)
    try:
        run_driver(out, env, tmp)
        attest(out, binary, pin)
        rows=[json.loads(line.split(" ",1)[1]) for line in (out/"driver.log").read_text().splitlines()
              if re.match("^G[14]-RECORD ",line)]
        assert rows[-1]==dict(case="complete",matrix=80,targets=2,rounds=2,private_inputs=0)
        assert [r["iteration"] for r in rows if r["case"]=="matrix"]==[1,2]
        assert [r["cli"] for r in rows if r["case"]=="editor"]==[binary]
        assert [r["rejected"] for r in rows if r["case"]=="legacy_client"]==[True]
        for target in ["aarch64-unknown-none","x86_64-unknown-none"]:
            def find(key):
                return [r for r in rows if r["case"]==key and r.get("target")==target]
            assert {r["command"] for r in find("compiled")}=={"check","build"}
            assert [r["exit"] for r in find("pair")]==[1,1,1,2,0,0]
            assert [r["order"] for r in find("priority")]==[[3,1,2,0]]
            a,=find("readonly")
            assert not a["io"] and not a["external"] and not a["l2"]
            assert a["states"]==["FOUND","DRAFT","STALE","UNKNOWN","DENIED","STALE"]
        put(out/"records.json",rows)
        require(sha(vsix) == sha(out / NAME) == PIN and sha(cli) == binary, "final G0 identity")
    finally:
        if tmp is not None:
            require(mark() == existing, "profile presence changed")
            scratch.cleanup()
    print("G4 7/7 phases, 29/29 events, 6/6 clean exits", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--vsix", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        execute(args)
    except Exception as exc:
        why = str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Za-z0-9 /.-]{1,90}", str(exc)) else type(exc).__name__
        print("HOLD editor", why, [(Path(f.filename).name, f.lineno)
                                   for f in traceback.extract_tb(exc.__traceback__)], flush=True)
        sys.exit(1)
