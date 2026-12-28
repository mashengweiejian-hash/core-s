"""Run once per native host after joint G0. No retry or score import."""
import json
import os
from pathlib import Path
import shutil
import signal
import threading
import subprocess as sp
import sys
import time

from freeze import HERE, OS, ROOT, EXE, check, read, save, sha

WORK, OUT = [Path(s).resolve() for s in sys.argv[1:]]
PY = [sys.executable, "-Bu"]
CLI = WORK / "candidate" / EXE
BASE = WORK / "release" / EXE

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



sys.path.insert(0,str(ROOT/"scripts/rc_guard"))
import control
import watch
GUARD=Path(os.environ["E"]) if OS=="darwin" else OUT
os.environ["STOP_ROOT"]=str(GUARD)
HOST={"darwin":"mac","linux":"linux","win32":"windows"}[OS]
for n in ["exits","watch","g5"]: (OUT/n).mkdir(mode=0o700)
ID=sha(WORK/"seal/seal.json")
results={}
metrics={}
def guard():
    if (GUARD/"STOP").exists(): raise InterruptedError("STOP")
    if OS=="darwin":
        if time.time()-(GUARD/"review/monitor").stat().st_mtime>100:
            control.stop(GUARD,"link","lost")
            raise RuntimeError("lost monitor")

def sig(*args):
    control.stop(GUARD,PHASE,"interrupt")
    raise InterruptedError()
for name in ("INT","TERM","HUP"):
    if hasattr(signal,"SIG"+name): signal.signal(getattr(signal,"SIG"+name),sig)

def pulse():
    while True:
        try:
            if OS=="darwin":
                (OUT/"pulse").touch()
                guard()
        except BaseException:
            control.stop(GUARD,PHASE,"loss")
        time.sleep(1)
if OS=="darwin": threading.Thread(target=pulse,daemon=True).start()

def event(label, **details):
    record = dict(stage=PHASE, state=label, epoch=time.time(), seconds=round(time.monotonic()-T0,3), **details)
    with (OUT/"events.jsonl").open("a",encoding="utf-8") as f:
        print(json.dumps(record,sort_keys=True),file=f)
    print(OS, PHASE, label, record["seconds"], flush=True)



def hosted_activity(timeout):
    """Account for peers on hosted runners. Never save process names or arguments."""
    if OS=="linux":
        # ps pcpu on GNU/Linux is a lifetime average. Observe current ticks instead.
        def ticks():
            data={}
            for item in Path("/proc").iterdir():
                if not item.name.isdecimal():
                    continue
                try:
                    tail=(item/"stat").read_bytes().rsplit(b") ",1)[1].split()
                    data[int(item.name)]=(int(tail[1]),int(tail[19]),int(tail[11])+int(tail[12]),
                                          item.stat().st_uid)
                except (FileNotFoundError,ProcessLookupError):
                    continue
            return data
        if timeout<0.6:
            raise TimeoutError()
        a=ticks()
        t=time.monotonic()
        time.sleep(.5)
        b=ticks()
        divisor=os.sysconf("SC_CLK_TCK")*(time.monotonic()-t)
        rows=[]
        for pid,(parent,born,total,uid) in b.items():
            delta=total-a[pid][2] if pid in a and a[pid][1]==born else total
            cpu=100*delta/divisor
            rows.append((pid,parent,cpu if uid==os.getuid() or cpu>=65 else 0.0))
    elif OS=="win32":
        # Include the worker's entire job tree, other builds and busy system processes.
        script=("$ErrorActionPreference='Stop'; "
                "Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | "
                "Where-Object { $_.IDProcess -gt 0 } | ForEach-Object { "
                "'{0} {1} {2} {3}' -f $_.IDProcess,$_.CreatingProcessID,$_.PercentProcessorTime,$_.Name }")
        raw=sp.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",script],
                            timeout=timeout,stderr=sp.PIPE,text=True,errors="replace")
        info={}
        for line in raw.splitlines():
            pid,parent,cpu,kind=line.split(None,3)
            if int(pid) in info: raise ValueError("duplicate PID")
            info[int(pid)]=(int(parent),float(cpu),kind.split("#")[0].lower())
        roots={pid for pid,(_,cpu,k) in info.items() if k.startswith("runner.worker") or
               k in {"rustc","cargo","cl","link","msbuild","cmake","ninja","clang","java"} or cpu>=65}
        if not any(k.startswith("runner.worker") for _,_,k in info.values()):
            raise ValueError("runner missing")
        while True:
            expanded=roots | {pid for pid,(pp,_,_) in info.items() if pp in roots}
            if roots==expanded: break
            roots=expanded
        rows=[(pid,parent,cpu if pid in roots else 0.0) for pid,(parent,cpu,_) in info.items()]
    else:
        raise RuntimeError("host")
    if len(rows)<2 or os.getpid() not in {r[0] for r in rows}:
        raise ValueError("process sample")
    return rows

def step(name,*args,limit=1200,debug=False,**env):
    global PHASE
    PHASE=name
    guard()
    control.quiet(GUARD,name,guard,sample=local.snapshot if OS=="darwin" else hosted_activity)
    if name=="cost":
        checks=[json.loads(row)for row in (GUARD/"quiet.jsonl").read_bytes().splitlines()]
        assert [x["steady"] for x in checks[-3:]]==[1,2,3]
        assert all(x["event"]=="cost-wait" and x["active"]==0 for x in checks[-3:])
    guard()
    assert sha(CLI)==ME["binary"]
    if debug:
        assert sha(WORK/"instrumented"/EXE)==ME["instrumented"]
        env.update(PATH=str(WORK/"instrumented")+os.pathsep+os.environ["PATH"])
    before=dict(os.environ)
    os.environ.update({k:str(v) for k,v in env.items()})
    event("start")
    log=OUT/"logs"/(name+".log")
    cmd=tuple(map(str,[*PY,HERE/"adapter.py",OUT,name,*args]))
    try:
        result=watch.watch(OUT/"watch"/name,ID,[watch.Stage(HOST,name,cmd,limit,40)])
    finally:
        for k in env:
            if k in before: os.environ[k]=before[k]
            else: os.environ.pop(k,None)
    if result["verdict"]!="complete":
        control.stop(GUARD,name,result["reason"])
        raise RuntimeError(name+" "+result["reason"])
    item=read(OUT/"exits"/(name+".json"))
    assert item["exit"]==0 and item["log_sha256"]==sha(log)
    assert result["peers"][0]["receipt"] and result["peers"][0]["drained"]
    results[name]=item
    event("exit",rc=item["exit"],log_sha256=item["log_sha256"])
    guard()
    assert sha(CLI)==ME["binary"]
    if debug: assert sha(WORK/"instrumented"/EXE)==ME["instrumented"]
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
    assert sha(OUT/"lock.json")==ID
    step("cost",*PY,HERE.parent/"cost/run.py","--release",BASE,"--cli",CLI,"--out",OUT/"cost",
         CORE_RC_CLI_SHA256=ME["binary"],limit=2700)
    assert sha(BASE)==ME["baseline"]
    rules=step("rules",*PY,"scripts/check_rules.py").read_bytes()
    for key in [b"60 stale lookups",b"30 cross-rule and 12 tamper refusals",b"6 cross-rule refusals"]:
        assert key in rules
    step("p2",*PY,HERE/"p2.py",CLI,ME["binary"],ME["host"])
    save(OUT/"rules.json",dict(stale=60,protocol1=dict(same=6,cross=30,tamper=12),
          sdk=dict(same=3,cross=6),protocol2=dict(same=3,cross=6,tamper=6,restored=3)))
    step("fmt","cargo","fmt","--all","--check")
    step("clippy","cargo","clippy","--workspace","--all-targets","--frozen","--","-D","warnings")
    assert not (ROOT/"target/capabilities").exists()
    step("workspace","cargo","test","--workspace","--frozen")
    capture("first")
    step("matrix","cargo","test","--frozen","-p","core-engine","--test","contracts","public_contracts","--","--exact")
    capture("second")
    step("wire",*PY,"scripts/check_m5_protocol.py")
    step("git",*PY,"scripts/check_m5_diff.py","--historical","--cli",CLI,limit=2700)
    step("enqueue",*PY,"scripts/check_enqueue.py")
    for phase,script in (("session","session"),("reuse","m2"),("lsp","lsp")):
        data=step(phase,*PY,"scripts/check_"+script+".py","--debug",debug=True,limit=2400).read_text()
        if phase=="session":
            assert "controlled races 48" in data and data.count("fresh epoch after crash")==3
            metrics.update(races=48,crashes=3)
        for prefix in ("G2 controls","G3 latency_us","G3 totals","session totals (disconnections excluded from server counters)"):
            for line in data.splitlines():
                if line.startswith(prefix+" "): metrics[prefix]=json.loads(line[len(prefix):])
    data=step("parity",*PY,"scripts/check_session_parity.py",CORE_SESSION_RELEASE=BASE,limit=1800).read_text()
    metrics["parity_cycles"]=data.count("cold fields and exit OK")
    assert metrics["parity_cycles"]==11 and "six explicit rules" in data
    if OS=="win32":
        # The G2 path and interrupted-slot controls instrument their own disposable copy.
        # They never supply the CLI or timings used by the locked cost stage.
        step("channel",*PY,"scripts/check_m2_windows.py","--out",OUT/"channel.json",limit=1800)
        assert read(OUT/"channel.json")["instrumented_sha256"] != ME["binary"]
    env=dict(CORE_G5_ARCHIVES=WORK/"archives",CORE_G5_OUT=OUT/"g5")
    for phase,script in (("guard","rc_guard/check"),("pr","check_pr_gate"),("readonly","check_readonly"),("public","g5_public/check")):
        step(phase,*PY,"scripts/"+script+".py",limit=2400,**env)
    if OS=="darwin":
        local.extra(step,PY,CLI,ME["binary"])
    if OS=="linux":
        step("p3",*PY,HERE.parent/"unix/p3.py",WORK/"archives/pkg-config-0.3.34.crate",OUT/"p3")
    for gate, path, params in [("bare","check_bare",()),("layout","check_layout",("all",)),
                               ("guards","check_guards",("all",))]:
        log=step(gate,*PY,"scripts/"+path+".py",*params,debug=gate=="bare",limit=4200)
        records=[json.loads(line.split(" ",1)[1]) for line in log.read_text().splitlines()
                 if line.startswith(("G1-RECORD ","G2-RECORD ","G3-RECORD "))]
        assert records[-1]["case"]=="complete"
        assert all(r["cli"]==ME["instrumented" if gate=="bare" else "binary"]
                   for r in records if r["case"]=="tools")
        if gate=="bare":
            assert records[-1]["build_cells"]==4
            assert [r for r in records if r["case"]=="rules"]==[
                dict(case="rules",old_stale=60,additional_stale=24,default="v0.6",rejected="v0.7")]
        elif gate=="layout":
            assert [r["decided"] for r in records if r["case"]=="score"]==[32,32,32]
        else:
            assert len([r for r in records if r["case"]=="complete"])==3
        save(OUT/"os"/(gate+".json"),records)
    step("os-editor",*PY,HERE.parent/"native/os_editor.py","--cli",CLI,"--vsix",WORK/"bundle/core-s-0.7.0.vsix",
         "--out",OUT/"os-editor",limit=1500)
    step("observation",*PY,HERE/"observation.py",OUT/"os"/"cost-v08.json",ME["binary"],limit=1500)
    step("native",*PY,HERE.parent/"native/run.py","--cli",CLI,"--out",OUT/"native",limit=4200)
    step("editor",*PY,HERE.parent/"native/editor.py","--cli",CLI,"--vsix",WORK/"bundle/core-s-0.7.0.vsix",
         "--out",OUT/"editor",limit=1500)
    if OS in ("darwin","linux"):
        step("history",*PY,HERE.parent/"unix/history.py","--cli",CLI,"--sha256",ME["binary"],"--out",OUT/"history",
             "--raw",OUT/"history-raw",limit=12000)
    PHASE="final"
    guard()
    check(LOCK,WORK)
    save(OUT/"summary.json",metrics)
    save(OUT/"result.json",dict(binary=ME["binary"],platform=OS,lock=ID,completed=list(results),
         seconds=time.monotonic()-T0,unix=OS!="win32"))
    event("PASS")


try:
    main()
except BaseException as error:
    control.stop(GUARD,PHASE,"failure")
    save(OUT/"HOLD.json",dict(phase=PHASE,failure=type(error).__name__,binary=ME["binary"]))
    event("HOLD")
    raise
