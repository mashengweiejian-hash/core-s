"""Black-box Stage 07.4. Only disposable business workspaces are modified."""
from setting import LEGACY, RULES
from pathlib import Path
import json,os,shutil,subprocess,sys,tempfile
from prove import ROOT,sha,stage,save

BINARY=ROOT/"bin/cargo-core"
HASH=json.loads((ROOT/"results/seal.json").read_text())["sha256"]
BASE=(ROOT/"queue-demo/queue/src/lib.rs").read_text()
STALE="        permit::restore(guard, log);\n        return Err(2);"
ACK="    if slot.state != state::HELD {"
def replace(s,old,new):
    assert old in s
    return s.replace(old,new,1)
LEAK=replace(BASE,STALE,"        return Err(2);")
ATOMIC=replace(BASE,STALE,"        permit::restore(guard, log);\n        slot.state = state::RETURNED;\n        return Err(2);")
DOUBLE=replace(BASE,ACK,"""    if slot.state == state::DONE && slot.version == version {
        bank.owner = slot.id;
        permit::pool::release(bank, slot.id, log)?;
        return Ok(());
    }
"""+ACK)

def bytes_used(d):
    if not d.exists():return dict(files=0,bytes=0,allocated=0)
    entries=[p.lstat() for p in d.rglob("*") if p.is_symlink() or p.is_file()]
    return dict(files=len(entries),bytes=sum(x.st_size for x in entries),allocated=sum(x.st_blocks*512 for x in entries))

class Trial:
    def __init__(self,d,folder,out):
        self.env=stage(d)
        self.env["PATH"]=str(BINARY.parent)+os.pathsep+self.env["PATH"]
        self.cwd=d/folder
        shutil.copytree(ROOT/folder,self.cwd,ignore=shutil.ignore_patterns("target"))
        self.target=d/"target"
        self.native=self.target/"core/v1/native"
        self.dest=out
        self.rows={}
        self.events=[]
        self.disk=[]
        self.measure("empty")
    def measure(self,k):
        self.disk.append(dict(stage=k,native=bytes_used(self.native),state=bytes_used(self.target/"core/v1"),target=bytes_used(self.target)))
    def cargo(self,*args,rc=0,data=None):
        assert sha(BINARY)==HASH
        p=subprocess.run(["cargo",*args],cwd=self.cwd,env=self.env,capture_output=True,text=True,input=data,timeout=150)
        assert p.returncode==rc,(args,rc,p.returncode,p.stdout[-1600:],p.stderr[-700:])
        assert sha(BINARY)==HASH
        return p
    def call(self,label,*args,rc=0,status="BOUNDED_PASS"):
        p=self.cargo("core",*args,*RULES, "--json",rc=rc)
        v=json.loads(p.stdout)
        assert str(self.cwd.parent) not in p.stdout
        assert v["status"]==status and v["command"]==args[0],v
        if args[0] in ("verify","replay"):
            assert v["l1"]["snapshot"]==v["snapshot"]
            if status in ("BOUNDED_PASS","COUNTEREXAMPLE"):
                assert v["l1"]["status"]=="PASS" and v["l2"]["evidence"]=="bounded_execution"
                assert v["l2"]["status"]==v["status"] and v["l2"]["snapshot"]==v["snapshot"]
        self.rows[label]=dict(argv=list(args),exit=rc,response=v)
        print(label,status,v.get("l2",{}).get("reason",""),flush=True)
        return v
    def verify(self,label,symbol,rc=0,status="BOUNDED_PASS",seed=7):
        return self.call(label,"verify",symbol,"--seed",str(seed),rc=rc,status=status)
    def evidence(self,ce):
        files=list((self.target/"core/v1").glob("*/counterexamples/"+ce+".json"))
        assert len(files)==1 and "ce_"+sha(files[0])==ce
        return files[0]
    def capture(self,label,symbol,size):
        x=self.verify(label,symbol,1,"COUNTEREXAMPLE")["l2"]
        ce=x["ce_id"]
        record=x["counterexample"]
        original=record["original"]
        small=record["minimal"]
        assert len(small["sequence"])==size and len(original["sequence"])>size
        assert original["failure"]["root"]==small["failure"]["root"]
        assert record["shrink"]["confirmed"] and record["shrink"]["shortlex_minimum"]
        path=self.evidence(ce)
        assert json.loads(path.read_text())==record
        shutil.copyfile(path,self.dest/path.name)
        rep=self.call(label+"-before","replay",ce,rc=1,status="COUNTEREXAMPLE")["l2"]
        assert rep["reproduced"] and not rep["different_failure"] and rep["trace"]==small["trace"]
        assert rep["origin_snapshot"]==rep["snapshot"]
        return ce,small
    def replay_fixed(self,label,ce):
        v=self.call(label,"replay",ce)["l2"]
        assert v["origin_snapshot"]!=v["snapshot"] and v["attempts"]==1
        assert not v["reproduced"] and not v["different_failure"] and not v["failure"]
        assert v["sequence"]==json.loads(self.evidence(ce).read_text())["minimal"]["sequence"]
    def export(self,key):
        save(self.dest/(key+".json"),dict(sha256=HASH,runs=self.rows,native=self.events,disk=self.disk))

def native_failure(r,name,predicate):
    r.cargo("check","--workspace","--frozen")
    p=r.cargo("test","--frozen","-p","queue","--test","behavior",predicate,"--","--exact",rc=101)
    assert predicate+" ... FAILED" in p.stdout and "1 failed" in p.stdout
    r.events.append(dict(variant=name,cargo_check=0,cargo_test=101,failed_assertion=predicate))

def run(r):
    src=r.cwd/"queue/src/lib.rs"
    adapter=r.cwd/"queue/tests/core_verify.rs"
    assert src.read_text()==BASE
    meta=json.loads(r.cargo("metadata","--format-version=1","--frozen").stdout)
    assert len(meta["workspace_members"])==3
    modules=sorted(str(p.relative_to(r.cwd)) for p in r.cwd.glob("*/src/*.rs"))
    assert len(modules)==8
    r.cargo("check","--workspace","--frozen")
    r.cargo("test","--workspace","--frozen")
    r.events.append(dict(variant="baseline",cargo_check=0,cargo_test=0,modules=modules))
    r.measure("native-baseline")
    first=r.call("initial","check",status="PASS")
    assert first["coverage"]==dict(roots=8,checked=8,unknown=0) and len(first["pending_l2"])==8
    r.measure("l1")
    src.write_text(LEAK)
    native_failure(r,"leak","stale_cancel_returns_only_the_guard_and_preserves_every_field")
    # Even a deliberately uncompilable integration target cannot mask L1.
    original=adapter.read_text()
    adapter.write_text('compile_error!("L2 must not build");\n')
    v=r.verify("guard-leak","queue::cancel",1,"REJECT")
    assert v["l2"]["status"]=="NOT_RUN" and any(d["symbol"]=="queue::cancel" and d["code"]=="MUST_EXIT" for d in v["diagnostics"])
    adapter.write_text(original)
    src.write_text(BASE.replace(STALE,"        if false {permit::restore(guard, log);}\n        return Err(2);"))
    dead=r.verify("dead-release","queue::cancel",1,"REJECT")
    assert dead["l2"]["status"]=="NOT_RUN" and any(d["code"]=="MUST_EXIT" for d in dead["diagnostics"])
    src.write_text(ATOMIC)
    native_failure(r,"atomic","stale_cancel_returns_only_the_guard_and_preserves_every_field")
    ce,small=r.capture("atomic","queue::cancel",2)
    assert small["sequence"]==[dict(op=0,args=[1]),dict(op=2,args=[1,0])]
    assert small["failure"]["root"]["fields"]==["/phase"] and small["failure"]["observation"]["actual"]["events"]==[0,13,23]
    assert r.verify("same-seed","queue::cancel",1,"COUNTEREXAMPLE")["l2"]["ce_id"]==ce
    src.write_text(ATOMIC.replace("slot.state = state::RETURNED;","slot.deadline = 0;",1))
    alt=r.call("different-cause","replay",ce,rc=1,status="COUNTEREXAMPLE")["l2"]
    assert alt["different_failure"] and not alt["reproduced"] and alt["failure"]["root"]["fields"]==["/deadline"]
    src.write_text(LEAK)
    assert r.call("replay-l1-gate","replay",ce,rc=1,status="REJECT")["l2"]["status"]=="NOT_RUN"
    src.write_text(BASE)
    r.replay_fixed("atomic-fixed",ce)
    adapter.write_text(original+"// changed observer\n")
    assert r.call("adapter-drift","replay",ce,rc=2,status="UNKNOWN")["l2"]["reason"]=="REPLAY_BINDING_CHANGED"
    adapter.write_text(original)
    path=r.evidence(ce)
    backup=path.read_bytes()
    path.write_bytes(backup[:40])
    assert r.call("damaged-record","replay",ce,rc=2,status="UNKNOWN")["l2"]["reason"]=="INVALID_RECORD"
    path.write_bytes(backup)
    r.measure("first-repair")
    src.write_text(DOUBLE)
    native_failure(r,"duplicate","repeated_ack_is_rejected_without_a_second_refund")
    double,small=r.capture("duplicate","queue::ack",3)
    assert small["sequence"]==[dict(op=0,args=[1]),dict(op=1,args=[1,1]),dict(op=1,args=[1,1])]
    assert small["trace"][1]["actual"]["events"]==small["trace"][2]["actual"]["events"]==[0,0,21]
    src.write_text(BASE)
    r.replay_fixed("duplicate-fixed",double)
    for op in ("claim","ack","cancel","expire"):
        v=r.verify("fixed-"+op,"queue::"+op)
        assert v["snapshot"]==first["snapshot"] and v["l2"]["attempts"]==6430
        assert len(v["l2"]["clause_hits"])==2 and set(v["l2"]["observed_exits"])=={"on_ok","on_err"}
    r.cargo("test","--workspace","--frozen")
    r.events.append(dict(variant="repaired",cargo_test=0))
    cmds="claim 2\ncancel 1 0\ncancel 1 1\nclaim 2\nexpire 2 1\nexpire 2 2\nack 2 2\n"
    def cli(cmd,data,rc=0):
        return r.cargo("run","--frozen","--quiet","-p","queue-cli","--",cmd,rc=rc,data=data)
    log=cli("run",cmds).stdout
    final=json.loads(cli("replay",log).stdout)
    assert final==[1,3,1,2,2,3,2,2,0]
    changed=replace(log," 13 23 "," 13 13 ")
    assert "event mismatch" in cli("replay",changed,1).stderr
    r.events.append(dict(variant="cli",commands=cmds,log=log,final=final,modified_log_exit=1))
    r.measure("final")
    assert not list(r.native.iterdir())
    r.export("pilot")

def launch(folder,fn):
    if not __debug__:raise RuntimeError("enable asserts")
    out=Path(sys.argv[1]).resolve()
    if out==(ROOT/"results").resolve():raise RuntimeError("use a fresh results directory")
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="l2-") as tmp:
        fn(Trial(Path(tmp).resolve(),folder,out))
if __name__=="__main__":
    launch("queue-demo",run)
