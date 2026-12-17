"""Drive the public Cargo subcommand. Oracle inputs never come from cache state."""
from setting import LEGACY, RULES
import csv
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import tempfile

from replay import Runner, SCHEMA, validate

def digest(b):
    return hashlib.sha256(b).hexdigest()

def save(d, name, rows):
    (d/name).write_text(json.dumps(rows, indent=2, ensure_ascii=False)+"\n")

def limit_stage():
    # Commit is far larger than the durable tombstone. The OS interrupts
    # the actual write, without a test branch in the production checker.
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    resource.setrlimit(resource.RLIMIT_FSIZE, (4096,4096))

class Matrix(Runner):
    def __init__(self,folder,quick=False):
        super().__init__(folder)
        self.quick=quick
        self.rows=[]
        self.probes=[]
        self.events=[]
        self.flags=[]
        self.old=None
        self.last=None

    @property
    def state(self):
        files=list((self.work/"target/core/v1").glob("*/state.json"))
        assert len(files)==1,files
        return files[0]

    def invoke(self,cmd,expected,opts=(),target=None):
        env=self.env.copy()
        if target:
            env["CARGO_TARGET_DIR"]=str(target)
        p=subprocess.run(["cargo","core",*cmd,*RULES, "--json","--stats",*self.flags,*opts],
                         cwd=self.demo,env=env,text=True,capture_output=True,timeout=180)
        assert p.returncode==expected,(cmd,self.flags,expected,p.returncode,p.stdout[-1800:],p.stderr[-900:])
        assert str(self.work) not in p.stdout and digest(self.binary.read_bytes())==self.digest
        return json.loads(p.stdout)

    def pair(self,name,exit=0,why=None,mode=None,run=None,hits=None):
        inc=self.invoke(["check"],exit)
        stats=inc.pop("cache")
        validate(inc,SCHEMA)
        before=digest(self.state.read_bytes())
        with tempfile.TemporaryDirectory(dir=self.work,prefix="clean-") as t:
            fresh=None if self.quick else Path(t)
            cold=self.invoke(["check"],exit,["--cold"],fresh)
            assert not list((Path(t)/"core").glob("**/state.json"))
        assert digest(self.state.read_bytes())==before
        clean=cold.pop("cache")
        assert clean["read"]=="cold" and not clean["published"] and not clean["reused"]
        assert inc==cold,(name,inc,cold)
        assert inc["status"]==("PASS","REJECT","UNKNOWN","ERROR")[exit]
        if why:
            assert any(why in [d["reason"],d["code"]] for d in inc["diagnostics"]),(why,inc)
        assert stats["published"]==(exit==0)
        assert not (set(stats["executed"]) & set(stats["reused"]))
        assert set(stats["executed"])|set(stats["reused"])==set(clean["executed"])
        if mode:
            assert stats["read"]==mode,(name,mode,stats)
        if mode in ("configuration","corrupt","revoked","interrupted","empty"):
            assert not stats["reused"],stats
        if run is not None:
            assert sorted(run)==stats["executed"],(name,stats)
        if hits is not None:
            assert hits==stats["reused"],(name,hits,stats)
        v=json.loads(self.state.read_bytes())
        if exit:
            assert v=={"status":"revoked","snapshot":inc["snapshot"]}
        else:
            payload=v["payload"]
            assert payload["snapshot"]==inc["snapshot"] and payload["status"]=="PASS"
            assert payload["binding"]["tools"]["binary"]==self.digest
            assert len(payload["database"]["ledger"]["roots"])==inc["coverage"]["roots"]
        row=dict(case=name,exit=exit,expected_cause=why,binary=self.digest,incremental=inc,cold=cold,
                 cache=stats,baseline=clean,origin="shared_native" if self.quick else "empty_target")
        self.rows.append(row)
        self.old,self.last=self.last,inc["snapshot"]
        print(name,inc["status"],stats["read"],"L1",len(stats["executed"]),"hits",len(stats["reused"]),flush=True)
        return stats

    def probe(self,cmd,key,expect="PASS",snap=None,rc=None):
        if rc is None:
            rc=0 if expect=="PASS" else 2
        before=self.state.read_bytes()
        q=self.invoke([cmd,key],rc,["--snapshot",snap] if snap else [])
        assert q["command"]==cmd and q["status"]==expect,q
        if rc:
            assert "result" not in q
        if expect=="STALE":
            assert before==self.state.read_bytes() and "cache" not in q
            assert q["coverage"]["checked"]==0 and not q["pending_l2"] and q["snapshot"]!=snap
        if not rc:
            assert not q["cache"]["executed"] and q["cache"]["read"]=="same"
            assert q["snapshot"]==self.last
        opts=["--cold"]+(["--snapshot",snap] if snap else [])
        cold=self.invoke([cmd,key],rc,opts)
        def semantics(v):
            data={k:val for k,val in v.items() if k!="cache"}
            if "result" in data:
                data["result"]={k:val for k,val in v["result"].items() if k!="last_change"}
            return data
        assert semantics(cold)==semantics(q),(cold,q)
        self.probes.append(dict(key=key,request=cmd,snapshot=snap,exit=rc,response=q,cold=cold))
        return q.get("result",q)

    def interrupted_commit(self):
        old=self.state.read_bytes()
        prior=set(self.state.parent.glob("stage-*.tmp"))
        p=subprocess.run([self.binary,"check",*RULES, "--json"],cwd=self.demo,env=dict(self.env,CARGO_CACHE_RUSTC_INFO="0"),
                         preexec_fn=limit_stage,capture_output=True,timeout=90)
        files=list(set(self.state.parent.glob("stage-*.tmp"))-prior)
        assert len(files)==1,(p.returncode,p.stdout[:300],p.stderr[:300],files)
        size=files[0].stat().st_size
        assert p.returncode in (-signal.SIGXFSZ,3) and size==4096
        assert json.loads(self.state.read_bytes())["status"]=="pending"
        assert b'"PASS"' not in p.stdout
        # A valid orphan from the preceding generation must also be ignored.
        (self.state.parent/"stage-orphan.tmp").write_bytes(old)
        self.events.append(dict(test="interrupted-commit",exit=p.returncode,
                                partial_bytes=size,active="pending",prior_valid_orphan=True))

    def export(self,d):
        d.mkdir(exist_ok=True,parents=True)
        save(d,"differential.json",self.rows)
        save(d,"agent.json",self.probes)
        save(d,"events.json",self.events)
        with (d/"matrix.csv").open("w",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(["case","status","cause","equal","read","published","executed","visited",
                             "reused","invalidated","cold_roots","snapshot"])
            for row in self.rows:
                v=row["incremental"]
                c=row["cache"]
                writer.writerow([row["case"],v["status"],row["expected_cause"],v==row["cold"],
                                 c["read"],c["published"],*[" ".join(c[k]) for k in ("executed","visited")],
                                 json.dumps(c["reused"]),json.dumps(c["invalidated"]),
                                 len(row["baseline"]["executed"]),v["snapshot"]])
