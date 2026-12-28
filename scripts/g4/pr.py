"""Controlled G4 gate. Host pins all inputs outside the subject, before reading a pair."""
import json
from pr_gate import run, verify_inputs, combine, git, require, STATES
from .source import TARGETS, SOURCES, PREFIX, BASE, sha, encode, manifest
from .fixture import emit, MANIFEST

SDK = {"core-contracts":"8a6dc0e4f2c0a475a96c709a843559bd17140872",
       "core-spec":"2fbc186552c0c8c44a71116d973be716c25f2a63"}
VERDICTS = ("NO_REGRESSION", "REGRESSION", "INCOMPLETE", "ERROR")
PAIRS = [
    ("saved","removed",1,"peek","VERIFIED_TO_REJECT"),
    ("saved","locked",1,"front","VERIFIED_TO_TRUSTED"),
    ("saved","opaque",1,"front","VERIFIED_TO_UNKNOWN"),
    ("opaque","opaque",2,None,None),
    ("removed","restore",0,None,None),
    ("restore","same",0,None,None),
]


def identity(q):
    require(all(not p.resolve().is_relative_to(q.repo) and p.is_file() and not p.is_symlink()
                for p in (q.cli, q.lab.policy)))
    return dict(tool=sha(q.cli.read_bytes()), approvals=sha(q.lab.policy.read_bytes()),
                sdk=sha(encode(SDK)), rules="v0.8")


def project(doc, allow):
    result={"verdict":VERDICTS[doc["exit_code"]]}
    if allow:
        result["changes"]=[[r["before"]["symbol"], loss] for r in doc["records"]
                           if r["before"] and r["before"]["symbol"] in allow
                           for loss in r["regressions"] if loss.startswith("VERIFIED_TO_")]
    return result


def gate(q, pair, t, pin):
    require(identity(q)==pin and t in TARGETS)
    ids=[q.commits[k] for k in pair]
    repo, env=q.repo,dict(q.env,GIT_NO_REPLACE_OBJECTS="1",GIT_OPTIONAL_LOCKS="0",GIT_NO_LAZY_FETCH="1")
    verify_inputs(repo,env,ids,MANIFEST)
    for k,oid in zip(pair,ids):
        require(git(repo,env,"show",oid+":"+MANIFEST)==manifest().encode())
        require(git(repo,env,"show",oid+":examples/console-queue/src/lib.rs")==SOURCES.get(k,BASE).encode())
        for name,value in SDK.items():
            require(git(repo,env,"rev-parse",oid+":crates/"+name).strip().decode()==value)
    args=[q.cli,"diff","--base",ids[0],"--head",ids[1],"--manifest-path",MANIFEST,"--rules","v0.8","--target",t]
    p=run(args+["--json"],repo,env)
    code=p.returncode
    if code==3:
        fault=json.loads(p.stdout)
        emit("diff_error",stage=fault.get("stage"),reasons=fault.get("incomplete"))
    require(code in (0,1,2) and p.stdout)
    doc=json.loads(p.stdout)
    emit("comparison",target=t,pair=list(pair),code=code,gaps=doc["incomplete"],
         transitions=[r["regressions"] for r in doc["records"] if r["regressions"]])
    require(doc["schema"]=="core.diff.v1" and doc["includes_uncommitted"] is False
            and doc["exit_code"]==code and doc["rules"]=="v0.8")
    for side,k,oid in zip(("base","head"),pair,ids):
        s=doc[side]
        cold=q.docs[t,k if k in SOURCES else "saved"]
        require(s["commit"]==oid and s["l2"]["executed"] is False and s["tools"]["platform"]["triple"]==t)
        require(set(s["roots"])==set(cold["roots"]))
        for name,r in s["roots"].items():
            other=cold["roots"][name]
            require(all(r[key]==other[key] for key in ("grade","evidence","boundaries","reasons")))
    require(code==combine([1 if any(r["regressions"] for r in doc["records"]) else 0,
                           2 if doc["incomplete"] or not doc["graph_complete"] else 0]))
    require(identity(q)==pin)
    return doc


def check(q):
    pin=identity(q)
    emit("pins",**pin)
    for field in ("tool","approvals","sdk"):
        try:
            gate(q,("saved","locked"),next(iter(TARGETS)),dict(pin,**{field:"0"*64}))
        except ValueError:
            continue
        raise AssertionError(field)
    q.source("compile_error!(\"not committed\");\n")
    results={}
    try:
        for t in TARGETS:
            for a,b,rc,name,reason in PAIRS:
                d=gate(q,(a,b),t,pin)
                minimal=project(d,set())
                if b!="opaque":
                    assert d["graph_complete"] and not d["incomplete"]
                assert minimal=={"verdict":VERDICTS[rc]}
                view=project(d,{PREFIX+"front",PREFIX+"peek"})
                if reason:
                    assert [PREFIX+name,reason] in view["changes"]
                if b=="removed":
                    row,=[r for r in d["records"] if r["before"]["symbol"]==PREFIX+"peek"]
                    path=[PREFIX+"front",PREFIX+"peek"]
                    assert any(x.get("head")==path for x in row["impact"])
                if (a,b)==("saved","locked"):
                    results[t]=view
                emit("pair",target=t,labels=[a,b],base=d["base"]["commit"],head=d["head"]["commit"],
                     exit=d["exit_code"],verdict=view["verdict"],loss=reason,
                     l2=False,uncommitted=False,minimal=list(minimal),receipt=sha(encode(d)))
            args=[q.cli,"diff","--rules","v0.8","--target",t,"--manifest-path",MANIFEST,
                  "--base",q.commits["saved"],"--head",q.commits["removed"]]
            # The ungranted built-in summary must keep all names and paths private.
            p=run(args+["--pr"],q.repo,q.env)
            assert p.returncode==1 and p.stdout.splitlines()[0]==("### Core S · "+STATES[1]).encode()
            assert PREFIX.encode() not in p.stdout
            err=run(args+["--json","--pr"],q.repo,q.env)
            assert err.returncode==3
            order=[combine(list(range(n+1))) for n in range(4)]
            assert order==[0,1,1,3] and combine([0,2])==2
            emit("priority",target=t,error=err.returncode,order=[3,1,2,0],pins_denied=3,hidden=True)
    finally:
        q.source(BASE)
    return results
