"""Run once per native host after independent G0. No retry or score import."""
import json
import official_assets as assets
import os
from pathlib import Path
import shutil
import signal
import threading
import subprocess as sp
import sys
import time

from freeze import DATA, canonical, native_slots, HERE, OS, ROOT, EXE, check, read, save, sha

WORK, OUT = [Path(s).resolve() for s in sys.argv[1:]]
PY = [sys.executable, "-Bu"]
CLI = WORK / "candidate" / EXE
BASE = WORK / "release" / EXE

LOCK = read(WORK/"seal/seal.json")
ME = LOCK["receipts"][OS]
T0 = time.monotonic()
assert __debug__ and not os.path.lexists(OUT)
OUT.mkdir(mode=0o700)
save(OUT/"START",dict(lock=sha(WORK/"seal/seal.json"),run=LOCK["run"],attempt=1,phase="functional"))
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
    if OS!="darwin":
        pulsefile=WORK/"lease"
        if not pulsefile.exists() or time.time()-pulsefile.stat().st_mtime>75:
            control.stop(GUARD,"link","lost")
            raise InterruptedError("lost local supervisor")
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
            (OUT/"pulse").touch()
            guard()
        except BaseException:
            control.stop(GUARD,PHASE,"loss")
        time.sleep(1)
threading.Thread(target=pulse,daemon=True).start()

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
    assert name not in results
    PHASE=name
    guard()
    if name in assets.READERS or name=="cost":
        assert assets.verify(WORK/"official", DATA, OS, ROOT)==ME["official"]
        assert sha(ROOT/"scripts/published.py")==DATA["asset_policy"]["reader_sha256"]
        if name=="cost":
            assert sha(BASE)==ME["baseline"]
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
    if name in assets.READERS or name=="cost":
        env.update(CORE_OFFICIAL_INPUT=WORK/"official")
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

def records(log,prefix):
    marker=prefix+" "
    return [json.loads(row[len(marker):]) for row in log.read_text(encoding="utf8",errors="replace").splitlines()
            if row.startswith(marker)]

def board(log,mixed):
    rows=records(log,"G4-V10" if mixed else "G4-RECORD")
    def select(label):
        return [r for r in rows if r.get("test" if mixed else "case")==label]
    editor,=select("editor")
    assert editor["vsix"]==DATA["vsix"] and editor["cli"]==ME["binary"]
    assert editor["untrusted"]==editor["writes"]==0 and len(editor["exits"])==6
    assert all(q["remaining"]==q["exit"]==0 and q["clear_samples"]>=3 for q in editor["exits"])
    assert editor["archive"]==DATA["editor"][{"darwin":"darwin-arm64","win32":"win32-x64-archive","linux":"linux-x64"}[OS]]["sha256hash"]
    complete,=select("complete")
    matrix=select("matrix")
    if mixed:
        tool,=select("tool")
        assert tool["tool"]==DATA["source_tree"] and len(matrix)==2
        assert all(r["digests"]==tool["digests"] and r["rows"]==162 for r in matrix)
        assert len(select("cold"))==54 and len(select("readonly"))==3
        assert all(not r["bins"] and not r["l2"] for r in select("cold"))
        assert complete==dict(test="complete",entries=4,targets=3,matrix=162,roots=156,rounds=2,private_inputs=0)
    else:
        assert select("official_matrix")==[dict(case="official_matrix",rows=80,rounds=2,rules="v0.8")]
        assert complete["matrix"]==80 and complete["targets"]==complete["rounds"]==2
        assert [r["iteration"] for r in matrix]==[1,2,1,2] and all(r["rows"]==80 for r in matrix)
    assert len(select("readonly"))==complete["targets"]
    return rows

def summarize(k,log,work):
    if k=="layout":
        rows=records(log,"G2-RECORD")
        scores=[r for r in rows if r["case"]=="score"]
        assert len(scores)==3 and all(r["counts"]==dict(V=27,F=5,U=8) and r["official"]==40 for r in scores)
        return rows
    if k=="methods":
        rows=records(log,"G2-V10")
        done=[x for x in rows if x["case"]=="complete"]
        assert len(done)==3 and {x["target"] for x in done}==set(DATA["targets"])
        assert all(x["cli"]==ME["binary"] and x["published"]==ME["baseline"] and len(x["families"])==7 for x in done)
        return rows
    if k=="binding":
        rows=records(log,"G3-RECORD")
        sample,=[r for r in rows if r["case"]=="identities"]
        assert sample["bare"]==dict(rule=8,target=16,both=16) and sample["host"]==dict(rule=4)
        assert rows[-1]["case"]=="complete" and sample["soft_rejected"]
        return rows
    if k=="archive":
        rows=records(log,"G3-RECORD")
        assert rows[-1]["case"]=="rollback" and rows[-1]["tamper"]=="INVALID_RECORD"
        return rows
    if k=="selection":
        rows=records(log,"G1-V10")
        assert rows[-1]["cells"]==6 and rows[-1]["stale"]==40 and not rows[-1]["tools_installed_by_checker"]
        return rows
    if k=="guards":
        rows=records(log,"G3-RECORD")
        assert len([x for x in rows if x["case"]=="complete"])==3
        return rows
    if k=="board08":
        return board(log,False)
    if k=="public97":
        rows=records(log,"G3-RECORD")
        s,=[r for r in rows if r.get("case")=="public97"]
        assert s["directories"]==2 and s["rules"]=="v0.8"
        assert s["common"]==read(OUT/"g5/public-result.json")["common96_sha256"]
        return rows
    if k.startswith("invoice-"):
        rows=[json.loads(s) for s in (work/k/"records/events.jsonl").read_bytes().splitlines()]
        assert rows[-1]["case"]=="complete" and rows[-1]["cli"]==ME["binary"]
        assert any(r.get("attempts")==411 and r["case"]=="l2" for r in rows)
        if k!="invoice-full":
            assert rows[-1]["rules"]==("v0.8" if k=="invoice-current" else "v1.0")
        assert all(r["expected"]==r["actual"] for r in rows if "expected" in r)
        return rows
    if k=="packages":
        import re
        entries=re.findall(rb"(?m)^([\w-]+)-0\.8\.0\.crate ([0-9a-f]{64})\r?$",log.read_bytes())
        assert [n.decode() for n,_ in entries]==["core-spec","core-contracts","core-engine","core-verify","cargo-core"]
        assert log.read_bytes().count(b"explicit consumer ")==4
        return {key.decode():v.decode() for key,v in entries}
    if k=="install":
        r=read(work/"dist/receipt.json")
        b=r["build"]
        assert b["binary"]==ME["binary"] and b["version"]==b["sdk"]=="0.8.0"
        assert b["revision"]==DATA["commit"] and b["lock"]==sha(ROOT/"Cargo.lock")
        assert r["client"]=="1.30.0" and r["pin"]==sha(work/"dist/bundle/SHA256SUMS")
        assert r["compiler_installs"]==r["global_config_writes"]==0
        return {n:r[n] for n in ("build","client","pin","compiler_installs","global_config_writes")}
    if k=="rollback":
        r=read(work/"dist/negative.json")
        assert r["rejected"]==len(set(r["malformed"]))==28
        assert all(r[p] for p in ("upgrade","rollback","ordinary","spaces","unicode","foreign","uninstalled"))
        return r
    return {"exit":0,"log":sha(log)}

def native():
    import tempfile
    slots=native_slots()
    done=[]
    with tempfile.TemporaryDirectory(prefix="n-") as d:
        work=Path(d).resolve(strict=True)
        bundle=work/"bundle"
        shutil.copytree(WORK/"bundle",bundle)
        values=dict(python=sys.executable,cli=CLI,old=BASE,bundle=bundle,work=work,product=DATA["commit"],
                    client=work/"client"/("cargo-binstall.exe" if OS=="win32" else "cargo-binstall"),
                    ctl=HERE.parent,installer=os.getenv("LOCAL_CLIENT"))
        for slot in slots:
            n=slot["id"]
            name=slot["stage"]
            extra=slot["mac_extra"] if OS=="darwin" else []
            args=[item.format_map(values) for item in slot["argv"]+extra]
            assert slot["tool"]=="candidate" and sha(BASE)==ME["baseline"]
            log=step(name,*args,limit=4200)
            facts=summarize(name,log,work)
            entry=dict(ordinal=n,stage=name,action=slot["action"],command=canonical(slot),cli=ME["binary"],
                       migrated_exit=results[name]["exit"],log=sha(log),facts=canonical(facts))
            save(OUT/"native"/(name+".json"),facts)
            done.append(entry)
            with (OUT/"native/results.jsonl").open("a",encoding="ascii") as f:
                print(json.dumps(entry,sort_keys=True),file=f)
    assert [v["ordinal"] for v in done]==list(range(1,36))
    save(OUT/"native/receipt.json",dict(plan=DATA["native35"],order=done))

def main():
    global PHASE
    guard()
    assert LOCK["run"]==os.environ["GITHUB_RUN_ID"] and LOCK["controller"]==os.environ["GITHUB_SHA"]
    assert CLI.samefile(shutil.which("cargo-core")) and not (ROOT/"target").exists()
    check(LOCK,WORK)
    save(OUT/"lock.json",LOCK)
    assert sha(OUT/"lock.json")==ID
    os.environ.update(CORE_G5_ARCHIVES=str(WORK/"archives"),CORE_G5_OUT=str(OUT/"g5"),
                      CORE_SESSION_RELEASE=str(BASE),RC_BINARY=ME["binary"],RC_PUBLISHED=ME["baseline"])
    if OS=="darwin":
        local.begin()
        step("trees",*PY,"scripts/vscode/test_processes.py")
        step("offline",*PY,GUARD/"offline.py",CLI)
        local.offline()
    step("fmt","cargo","fmt","--all","--check")
    step("clippy","cargo","clippy","--workspace","--all-targets","--frozen","--","-D","warnings")
    step("workspace","cargo","test","--workspace","--frozen",limit=2400)
    log=step("bare",*PY,"scripts/check_bare.py",debug=True,limit=4200)
    b=records(log,"G1-RECORD")
    assert b[-1]["build_cells"]==4
    save(OUT/"bare.json",b)
    native()
    step("enqueue",*PY,"scripts/check_enqueue.py")
    for name,script in (("session","session"),("reuse","m2"),("lsp","lsp")):
        step(name,*PY,"scripts/check_"+script+".py","--debug",debug=True,limit=2400)
    if OS=="win32":
        step("channel",*PY,"scripts/check_m2_windows.py","--out",OUT/"channel.json",limit=1800)
        assert read(OUT/"channel.json")["instrumented_sha256"]!=ME["binary"]
    for name,script in (("guard","rc_guard/check"),("pr","check_pr_gate"),("readonly","check_readonly")):
        step(name,*PY,"scripts/"+script+".py",limit=2400)
    shutil.copytree(WORK/"bundle",WORK/"bundle-general")
    step("editor",*PY,"scripts/vscode/editor.py","--bundle",WORK/"bundle-general",limit=1800)
    log=step("board10",*PY,"scripts/event_board/check.py",WORK/"bundle",limit=2400)
    save(OUT/"board10.json",board(log,True))
    if OS=="darwin":
        local.finish()
    check(LOCK,WORK)
    step("cost",*PY,HERE.parent/"cost/run.py","--release",BASE,"--cli",CLI,"--out",OUT/"cost",
         CORE_RC_CLI_SHA256=ME["binary"],limit=2700)
    check(LOCK,WORK)
    step("observe",*PY,HERE/"observation.py",OUT/"observation",ME["binary"],limit=3600)
    PHASE="seal"
    guard()
    check(LOCK,WORK)
    assert len(read(OUT/"observation/summary.json")["groups"])==12 and read(OUT/"cost/result.json")["status"]=="PASS"
    assert all((OUT/"g5"/name).is_file() for name in ("rc-guard.json","pr.json","readonly.json","public-result.json","public-projection.json"))
    save(OUT/"result.json",dict(binary=ME["binary"],platform=OS,lock=ID,completed=list(results),seconds=time.monotonic()-T0))
    event("PASS")

try:
    main()
except BaseException as error:
    control.stop(GUARD,PHASE,"failure")
    save(OUT/"HOLD.json",dict(phase=PHASE,failure=type(error).__name__,binary=ME["binary"]))
    event("HOLD")
    raise
