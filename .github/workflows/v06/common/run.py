"""Run once per native host after joint G0. No retry or score import."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import time

from freeze import HERE, OS, ROOT, EXE, check, read, save, sha

WORK, OUT = [Path(s).resolve() for s in sys.argv[1:]]
PY = [sys.executable, "-Bu"]
CLI = WORK / "candidate" / EXE
BASE = WORK / "release" / EXE
STOP = os.environ.get("RC_STOP_FILE")
LOCK = read(WORK/"seal/seal.json")
ME = LOCK["receipts"][OS]
T0 = time.monotonic()
OUT.mkdir(mode=0o700)
(OUT/"logs").mkdir()
PHASE = "G0"
os.environ.update(PATH=str(CLI.parent)+os.pathsep+os.environ["PATH"],
                  PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", CARGO_TERM_COLOR="never")
if OS == "darwin":
    sys.path.insert(0,str(Path(os.environ["E"])/"tools"))
    import local


def guard():
    if STOP and Path(STOP).exists():
        raise RuntimeError("STOP")


def event(label, **details):
    record = dict(stage=PHASE, state=label, epoch=time.time(), seconds=round(time.monotonic()-T0,3), **details)
    with (OUT/"events.jsonl").open("a",encoding="utf-8") as f:
        print(json.dumps(record,sort_keys=True),file=f)
    print(OS, PHASE, label, record["seconds"], flush=True)


def quiet(name):
    guard()
    if OS=="darwin":
        local.quiet(name,guard)


def step(name, *args):
    global PHASE
    PHASE=name
    guard()
    assert sha(CLI)==ME["binary"]
    event("start")
    log=OUT/"logs"/(name+".log")
    with log.open("xb") as f:
        p=sp.Popen(args,stdout=f,stderr=sp.STDOUT,start_new_session=bool(STOP))
        if STOP:
            try:
                while p.poll() is None:
                    guard()
                    time.sleep(1)
            except BaseException:
                if p.poll() is None:
                    os.killpg(p.pid,signal.SIGTERM)
                    try:
                        p.wait(timeout=5)
                    except sp.TimeoutExpired:
                        os.killpg(p.pid,signal.SIGKILL)
                        p.wait()
                raise
        code=p.wait()
    event("exit",rc=code,log_sha256=sha(log))
    if code:
        raise RuntimeError(name+" returned "+str(code))
    guard()
    assert sha(CLI)==ME["binary"]
    return log


def capture(label):
    folder=OUT/"matrix"/label
    folder.parent.mkdir(exist_ok=True)
    shutil.move(ROOT/"target/capabilities",folder)
    for v,rel,n,k in [("v0.5","",36,72),("v0.6","v0.6",127,199)]:
        for ext in ("md","json"):
            f="capabilities."+ext
            assert (folder/rel/f).read_bytes()==(ROOT/"docs"/v/f).read_bytes(),(v,f)
        j=read(folder/rel/"capabilities.json")
        assert j["cases"]==n and j["evaluations"]==len(j["rows"])==k and j["failed"]==0


def main():
    global PHASE
    guard()
    assert LOCK["run"]==os.environ["GITHUB_RUN_ID"] and LOCK["controller"]==os.environ["GITHUB_SHA"]
    assert CLI.samefile(shutil.which("cargo-core"))
    assert not (ROOT/"target").exists()
    check(LOCK,WORK)
    save(OUT/"lock.json",LOCK)
    quiet("rules")
    rules=step("rules",*PY,"scripts/check_rules.py").read_bytes()
    for key in [b"60 stale lookups",b"30 cross-rule and 12 tamper refusals",b"6 cross-rule refusals"]:
        assert key in rules
    quiet("p2")
    step("p2",*PY,HERE/"p2.py",CLI,ME["binary"],ME["host"])
    save(OUT/"rules.json",dict(stale=60,protocol1=dict(same=6,cross=30,tamper=12),
          sdk=dict(same=3,cross=6),protocol2=dict(same=3,cross=6,tamper=6,restored=3)))
    step("fmt","cargo","fmt","--all","--check")
    step("clippy","cargo","clippy","--workspace","--all-targets","--frozen","--","-D","warnings")
    assert not (ROOT/"target/capabilities").exists()
    quiet("workspace")
    step("workspace","cargo","test","--workspace","--frozen")
    capture("first")
    step("matrix","cargo","test","--frozen","-p","core-engine","--test","contracts","public_contracts","--","--exact")
    capture("second")
    quiet("cost")
    step("cost",*PY,HERE.parent/"cost/formal.py","--baseline",BASE,"--candidate",CLI,
         "--baseline-sha256",ME["baseline"],"--candidate-sha256",ME["binary"],"--out",OUT/"cost")
    assert sha(BASE)==ME["baseline"]
    quiet("protocol")
    step("wire",*PY,"scripts/check_m5_protocol.py")
    step("git",*PY,"scripts/check_m5_diff.py","--historical","--cli",CLI)
    step("enqueue",*PY,"scripts/check_enqueue.py")
    old=[]
    for i in [1,2]:
        log=step("pilot-"+str(i),*PY,"scripts/v05/public.py","--compare-v05","--only","pilot",
                 "--cli",CLI,"--archive",WORK/"archives/pkg-config-0.3.34.crate")
        row,=[json.loads(s) for s in log.read_bytes().splitlines() if s.startswith(b'{"attempts":')]
        old.append(row)
    assert old[0]==old[1]
    save(OUT/"old-pilot.json",old)
    step("public",*PY,HERE/"public97.py","--binary",CLI,"--archives",WORK/"archives","--out",OUT/"public")
    if OS=="darwin":
        local.extra(step,PY,CLI,ME["binary"])
    if OS=="linux":
        step("p3",*PY,HERE.parent/"unix/p3.py",WORK/"archives/pkg-config-0.3.34.crate",OUT/"p3")
    quiet("native")
    step("native",*PY,HERE.parent/"native/run.py","--root",ROOT,"--binary",CLI,"--out",OUT/"native")
    if OS in ("darwin","linux"):
        quiet("history")
        step("legacy",*PY,HERE.parent/"unix/legacy.py","--binary",CLI,"--sha256",ME["binary"],"--out",OUT/"legacy")
        quiet("history06")
        h=OUT/"history06"
        args=["--binary",CLI,"--save",h]
        log=step("history06",*PY,"scripts/v06/history_scan.py",*args)
        shutil.copyfile(log,h/"v0.6.log")
        result=step("verify06",*PY,"scripts/v06/history_verify.py",*args).read_bytes()
        assert b"520/520, 3/3 replay bindings" in result
        save(OUT/"history.json",dict(binary=ME["binary"],legacy=read(OUT/"legacy/complete.json"),
             explicit=520,links=3,registration=sha(ROOT/"docs/v0.6/history.json"),unregistered=0))
    PHASE="final"
    guard()
    check(LOCK,WORK)
    save(OUT/"complete.json",dict(binary=ME["binary"],platform=OS,
         lock=sha(OUT/"lock.json"),projection=sha(OUT/"public/projection.json"),
         seconds=time.monotonic()-T0,unix=OS!="win32"))
    event("PASS")


try:
    main()
except BaseException as error:
    if STOP and not Path(STOP).exists():
        Path(STOP).write_text("HOLD "+PHASE+"\n")
    save(OUT/"HOLD.json",dict(phase=PHASE,failure=type(error).__name__,binary=ME["binary"]))
    event("HOLD")
    raise
