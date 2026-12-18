"""Immutable input, append-only event log, strictly local executables."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "scripts/m4"
HOME = Path(os.getenv("M4_HOME", str(Path(os.getenv("RUNNER_TEMP","."))/"m4"))).resolve()
OUT = HOME/"out"
LOCK = HOME/"lock"
ARM = {"win32":"windows", "linux":"linux", "darwin":"mac"}[sys.platform]
HOST = {"mac":"aarch64-apple-darwin","linux":"x86_64-unknown-linux-gnu","windows":"x86_64-pc-windows-msvc"}
EXE = "cargo-core.exe" if ARM=="windows" else "cargo-core"
BIN = HOME/"pack/install/bin"/EXE
OLD = HOME/("362fda9" if ARM=="windows" else "v0.2.1")/"bin"/EXE
REG = HERE/"registration.json"
sys.path[:0]=[str(ROOT/"scripts"),str(ROOT/"skills/core-rust/scripts")]
assert __debug__ and os.environ.get("CARGO_NET_OFFLINE")=="true"


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hashfile(path):
    return sha(path.read_bytes())


def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":")).encode()


def save(path,obj):
    with path.open("xb") as writer:
        writer.write(canonical(obj)+b"\n")


def load(path):
    return json.loads(path.read_bytes())


def line(name,obj):
    with (OUT/(name+".jsonl")).open("ab") as f:
        f.write(canonical(obj)+b"\n")


def event(what,**kw):
    d=dict(at=now(),what=what,**kw)
    line("events",d)
    print(d,flush=True)


def output(*cmd):
    return subprocess.check_output(cmd,cwd=ROOT).decode().strip()


def revision():
    return output("git","rev-parse","HEAD")


def anchors():
    r=load(REG)
    assert revision()==os.environ.get("GITHUB_SHA",revision())
    assert output("git","rev-parse","HEAD^")==r["base"]["commit"]
    assert output("git","rev-parse",r["base"]["commit"]+"^{tree}")==r["base"]["tree"]
    for name,expect in r["inputs"].items():
        assert hashfile(ROOT/name)==expect, name
    assert output("git","status","--porcelain","--untracked-files=no")==""
    return dict(registration=hashfile(REG),sha=revision(),tree=output("git","rev-parse","HEAD^{tree}"),
                source=r["base"],seed_commitment=r["commitment"],oracle=r["inputs"]["scripts/m4/oracle.py"],
                generator=r["inputs"]["scripts/m4/factory.py"])


def check_bin():
    receipt=load(LOCK/"receipt.json")
    assert hashfile(BIN)==receipt["exe"] and hashfile(OLD)==receipt["baseline"]
    assert Path(shutil.which("cargo-core")).samefile(BIN)
    return receipt


def alive():
    if (HOME/"STOP").exists():
        raise RuntimeError("peer stopped")
    if shutil.disk_usage(HOME).free < 900*1024**2:
        raise RuntimeError("disk guard")


def run(key,cmd,cwd=ROOT,env=None,timeout=300,ok=(0,)):
    alive()
    start=time.perf_counter_ns()
    cmd=list(map(str,cmd))
    try:
        a=subprocess.run(cmd,cwd=cwd,env=env,capture_output=True,timeout=timeout)
    except subprocess.TimeoutExpired as err:
        line("raw",dict(key=key,argv=cmd,timeout=timeout,ms=(time.perf_counter_ns()-start)/1e6,
                        output=(err.stdout or b"").decode(errors="replace"),
                        stderr=(err.stderr or b"").decode(errors="replace")))
        raise
    ms=(time.perf_counter_ns()-start)/1e6
    line("raw",dict(key=key,argv=cmd,ms=ms,rc=a.returncode,stdout=a.stdout.decode(errors="replace"),
                    stderr=a.stderr.decode(errors="replace")))
    assert a.returncode in ok,(key,a.returncode)
    return a.stdout,a.returncode,ms


def cargo_env(folder):
    return dict(os.environ,CARGO_TARGET_DIR=str(folder/"target"))
