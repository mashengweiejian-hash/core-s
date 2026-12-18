"""Materialize once. The truth table precedes the first subprocess."""
from base import *
import agent
import factory
import native
import oracle
from check_m3 import verdict, digest
import tempfile


def materialize(seed):
    cases={}
    truth={}
    for gate,f,i,arm in oracle.names():
        key=f"{gate}.{f}.{i+1}.{arm}"
        p=factory.parameters(seed,gate,f,i,arm=="outside")
        row=cases[key]=dict(p=p,f=f,i=i,arm=arm,gate=gate)
        if gate=="G3":
            row["project"]=factory.semantic(p,f,i,arm)
            truth[key]=oracle.semantic(f,i,arm,p)
        elif gate=="G4":
            row["project"],row["rules"]=factory.operation(p,f,i,arm)
            row["alternate"],policy=factory.operation(p,f,i,arm,True)
            assert row["rules"]==policy
            truth[key]=oracle.action(f,i,arm,p)
        else:
            truth[key]=dict(recovered=True,probe=f,challenge=arm=="challenge")
    assert len(cases)==len(truth)==102
    save(OUT/"cases.json",cases)
    save(OUT/"truth.json",truth)
    event("generated",cases=hashfile(OUT/"cases.json"),truth=hashfile(OUT/"truth.json"))
    return cases,truth


def create(home,key,project,target=None,compile_first=True):
    work=home/"examples"/project["folder"]
    env=cargo_env(home if target is None else target)
    for name in ("core-contracts","core-spec"):
        shutil.copytree(ROOT/"crates"/name,home/"crates"/name,ignore=shutil.ignore_patterns("target"))
    def crate(where,lib,src,root=False):
        (where/"src").mkdir(parents=True)
        manifest=f'[package]\nname="{lib}"\nversion="0.2.1"\nedition="2021"\n'
        if root:
            manifest+="[workspace]\n"
        path="../../" if root else "../../../"
        manifest+='[dependencies]\ncore-contracts={path="'+path+'crates/core-contracts", version="=0.2.1"}\n'
        if root:
            for alias,(pkg,text) in project["deps"].items():
                crate(where/alias,pkg,text)
                manifest+=f'{alias}={{path="{alias}",package="{pkg}"}}\n'
            manifest+=project["meta"]
        (where/"Cargo.toml").write_bytes(manifest.encode())
        (where/"src/lib.rs").write_bytes(src.encode())
    crate(work,project["lib"],project["source"],True)
    run(key,["cargo","generate-lockfile","--offline"],work,env)
    if compile_first:
        run(key,["cargo","check","--workspace","--frozen"],work,env)
    return work,env


def inspect(key,pair,*flags,cli=BIN,rc=(0,1,2)):
    raw,returncode,ms=run(key,[cli,"check","--json","--stats",*flags],*pair,ok=rc)
    j=json.loads(raw)
    assert ["PASS","REJECT","UNKNOWN"][returncode]==j["status"]
    return j,ms


def semantic(key,home,row,want):
    pair=create(home,key,row["project"],HOME/"native-cache")
    def stats(d):
        return dict(status=d["status"],coverage=d["coverage"],
                    errors=[{k:x.get(k) for k in ("code","symbol","path","reason")}
                            for x in d["diagnostics"] if x["severity"]!="warning"])
    old=stats(inspect(key,pair,"--rules","v0.2")[0])
    code=want["code"]
    rc={"PASS":0,"UNKNOWN":2}.get(code,1)
    j,_=inspect(key,pair,"--rules","v0.3",rc=(rc,))
    new=stats(j)
    assert j["cache"]["published"]==(rc==0)
    if rc==2:
        assert any(x["code"]=="UNKNOWN" for x in new["errors"]),key
    else:
        root=row["p"]["lib"]+"::"+row["p"]["run"]
        assert new["coverage"]["roots"]==(5 if row["f"]=="group" else 1),new
        if rc:
            assert any(x["code"]==code and x["symbol"]==root and
                       (not want["reason"] or x["reason"]==want["reason"]) and
                       all(token in " ".join(x["path"]) for token in want["path"])
                       for x in new["errors"]),key
        else:
            assert not new["errors"] and not new["coverage"]["unknown"]
    return dict(old=old,new=new,ordinary=True,code=code)


def apply(key,home,project,site,op,roots):
    start=site["start"]
    end=site.get("end",start)
    data=project["source"].encode()
    text=op["call_path"]+"("+",".join(op["arguments"])+")"
    if op["kind"]=="insert":
        text+=";"
    elif op["propagate"]:
        text+="?"
    project=dict(project,source=(data[:start]+text.encode()+data[end:]).decode())
    pair=create(home/"independent",key,project,HOME/"apply-cache")
    j,_=inspect(key,pair,"--rules","v0.3","--schema","core.agent.v2","--cold",rc=(0,))
    assert j["coverage"]["roots"]==roots and not j["cache"]["advice"]["cargo_checks"]
    return dict(roots=roots,source=sha(project["source"].encode()),edit=text)


def action(key,home,row,want):
    projections=[]
    samples=[]
    fixed=None
    path=home/"allow.json"
    save(path,row["rules"])
    rules=agent.policy(path)
    p=row["p"]
    root=p["lib"]+"::"+p["run"]
    for field in ("project","alternate"):
        project=row[field]
        source=project["source"]
        pair=create(home/field,key,project,HOME/"native-cache")
        work=pair[0]
        before=digest(work)
        args=["--rules","v0.3","--schema","core.agent.v2","--operation-policy",json.dumps(row["rules"])]
        off,_=inspect(key,pair,*args,"--no-suggestions",rc=(1,))
        on,ms=inspect(key,pair,*args,rc=(1,))
        assert verdict(off)==verdict(on) and off["snapshot"]==on["snapshot"]
        assert not off["cache"]["advice"]["cargo_checks"]
        assert before==digest(work) and not list(work.parent.glob(".core-preview-*"))
        assert on["schema"]=="core.agent.v2" and not on["cache"]["published"]
        errors=[d for d in on["diagnostics"] if d["severity"]!="warning"]
        assert len(errors)==1
        d=errors[0]
        assert d["code"]==row["f"] and d["symbol"]==root
        assert d["operations_status"]=="complete" and d["available_operations"]==want,key
        out=agent.project(on,rules)
        out.pop("snapshot",None)
        assert len(out["diagnostics"])==1
        copied=json.loads(canonical(want))
        for op in copied:
            op["guarantees"].sort()
        assert out["diagnostics"][0]["available_operations"]==copied
        data=canonical(out)
        assert not any(w.encode() in data for w in (p["raw"],"hidden_","warning","src/","cache","span","stats"))
        projections.append(data)
        line("public",dict(id=key,field=field,view=out,sha=sha(data)))
        if want:
            site=d["site"]
            assert site["scope"]==root and Path(site["file"]).as_posix()=="src/lib.rs"
            if row["f"]=="MUST_EXIT":
                assert site["start"]==source.index("{}",source.index("fn "+p["run"]))+1
            else:
                raw=("hidden_b_" if field=="alternate" else "hidden_a")+p["raw"]
                name=raw+"("+p["arg"]+")"
                assert source.count(name)==1 and source[site["start"]:site["end"]]==name
            if field=="project":
                fixed=apply(key,home,project,site,want[0],on["coverage"]["roots"])
        samples.append(dict(ms=ms,advice=on["cache"]["advice"],public=sha(data),verdict=sha(canonical(verdict(on)))))
    assert projections[0]==projections[1]
    return dict(samples=samples,applied=fixed,expected=want,exact=True,stable=True)


def execute(seed):
    cases,truth=materialize(seed)
    for n,(key,row) in enumerate(cases.items(),1):
        alive()
        event("begin",id=key,n=n)
        with tempfile.TemporaryDirectory(prefix="m4-") as temp:
            home=Path(temp).resolve()
            if row["gate"]=="G1":
                result=native.exercise(key,home,row["p"],row["f"],row["arm"])
            elif row["gate"]=="G3":
                result=semantic(key,home,row,truth[key])
            else:
                result=action(key,home,row,truth[key])
        line("decisions",dict(id=key,n=n,passed=True,result=result))
    for name in ("native-cache","apply-cache"):
        shutil.rmtree(HOME/name)
    event("matrix",accepted=102)
