"""Isolated v1.0 observations. Nine independent samples, no speed gate."""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time
from freeze import DATA, ROOT, save, sha, canonical, read
sys.path[:0]=[str(ROOT/"scripts/event_board"),str(ROOT/"scripts")]
from trial import Board, LOCK, project, preflight
from board import TARGETS, SOURCES, matrix

def check(q,t):
    out=sp.run([q.cli,"check","--stats","--no-suggestions","--rules","v1.0","--json",
                "--schema","core.agent.v3","--target",t,"-p","logic","--lib","--features","proof"],
               cwd=q.app,env=q.env,capture_output=True,timeout=180)
    d=json.loads(out.stdout)
    assert not out.stderr and d["strict_exit_code"]==out.returncode
    return d

def measure(op):
    start=time.monotonic_ns()
    value=op()
    return time.monotonic_ns()-start,value

def verify(q,d,case,t,expected):
    assert sha(q.src)==LOCK["variants"][case]
    rows,_=project(q,d,case,t)
    assert rows==[x for x in expected if x["target"]==t and x["id"].split(".")[1]==case]
    return {k:d[k] for k in ("snapshot","roots","diagnostics","status","coverage")}

def configuration(q,t,previous):
    d=q.cold(t,"saved")
    assert d["platform"]==previous["platform"] and d["coverage"]==previous["coverage"]
    return d

def main(folder,cli):
    spec=read(ROOT/"docs/v1.0/observation.lock.json")
    assert DATA["observation"]==spec and spec["samples"]==9 and spec["targets"]==list(TARGETS)
    assert spec["observations"]==["cold","warm-edit","build","configuration"]
    assert spec["inputs"]=={k:LOCK["variants"][k] for k in ["saved","bounds"]}
    assert spec["threshold"] is None and spec["rules"]=="v1.0"
    expected=json.loads(preflight()[0])
    folder.mkdir(mode=0o700)
    records=[]
    for t in TARGETS:
        for index in range(1,10):
            with tempfile.TemporaryDirectory(prefix="obs-") as tmp:
                q=Board(Path(tmp).resolve()/"board")
                assert sha(q.cli)==cli
                q.review()
                q.source(SOURCES["saved"])
                # Remove only this sample's disposable build and receipt cache.
                import shutil
                dest=q.app/"target"
                if dest.exists():
                    assert dest.resolve()==dest and dest.is_relative_to(q.base)
                    shutil.rmtree(dest)
                assert not dest.exists()
                def record(kind,ns,proof):
                    assert ns>0
                    row=dict(triple=t,index=index,kind=kind,ns=ns,evidence=canonical(proof),error=None)
                    with (folder/"raw.jsonl").open("a",encoding="ascii") as fp:
                        print(json.dumps(row,sort_keys=True),file=fp,flush=True)
                    records.append(row)
                ns,d=measure(lambda:q.cold(t,"saved"))
                base=verify(q,d,"saved",t,expected)
                record("cold",ns,base)
                warm=check(q,t)
                assert all(warm[k]==v for k,v in base.items())
                q.source(SOURCES["bounds"])
                ns,edited=measure(lambda:check(q,t))
                changed=verify(q,edited,"bounds",t,expected)
                assert edited["snapshot"]!=base["snapshot"]
                q.source(SOURCES["saved"])
                restored=check(q,t)
                assert all(restored[k]==v for k,v in base.items())
                record("warm-edit",ns,changed)
                ns,built=measure(lambda:q.compile("build",t,"proof",unconditional_sdk=True))
                assert built["unit"] and "proof" in built["features"]
                record("build",ns,built)
                ns,cfg=measure(lambda:configuration(q,t,d))
                assert verify(q,cfg,"saved",t,expected)==base and sha(q.cli)==cli
                record("configuration",ns,cfg["platform"])
    assert len(records)==108
    stats=[]
    for target in TARGETS:
        for item in spec["observations"]:
            xs=sorted(r["ns"] for r in records if r["triple"]==target and r["kind"]==item)
            assert len(xs)==9
            stats.append(dict(triple=target,kind=item,count=len(xs),p50=xs[4],p95=xs[8],max=xs[-1],errors=0))
    save(folder/"summary.json",dict(unit="ns",rule="v1.0",spec=canonical(spec),raw=sha(folder/"raw.jsonl"),
                                     threshold=None,groups=stats,binary=cli))

if __name__=="__main__":
    main(Path(sys.argv[1]),sys.argv[2])
