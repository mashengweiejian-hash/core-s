"""Four shared insertion workloads. No model, no trimming, no synthesized timings."""
from base import *
from statistics import median
import tempfile
import trial
from check_m3 import OPEN,LEAK,SAFE


def footprint(target):
    rows={}
    if target.exists():
        for path in target.rglob("*"):
            if path.is_file() and not path.is_symlink():
                s=path.stat()
                rows[path.relative_to(target).as_posix()]=(s.st_size,s.st_mtime_ns,s.st_ino)
    return rows


def workload(name):
    count={"success":0,"none":0,"single":1,"multiple":2}[name]
    api=OPEN.split("pub fn pay")[0].split("#[core_contracts::contract(no_alloc")[0]
    src={"success":SAFE+"pub fn run(value:u8)->u8{value}",
         "none":api+LEAK,"single":OPEN+LEAK,
         "multiple":OPEN+OPEN[OPEN.index("#[core_contracts::contract(no_alloc"):].replace("fn pay","fn remit")+LEAK}
    return dict(lib="meter",folder="measure",deps={},source=src[name],meta=""),count


def sample(pair,key,mode,name,new,count):
    cli=BIN if new else OLD
    flags=["--rules","v0.3","--schema","core.agent.v2"] if new else (
           ["--rules","v0.2"] if ARM=="windows" else [])
    def invoke(phase):
        j,ms=trial.inspect(key+"/"+phase,pair,*flags,cli=cli,rc=(0 if name=="success" else 1,))
        errors=[d for d in j["diagnostics"] if d["severity"]!="warning"]
        if name=="success":
            assert not errors and not j["cache"].get("previews")
            if new:
                assert j["cache"]["advice"]["cargo_checks"]==0
        else:
            d,=errors
            assert d["code"]=="MUST_EXIT" and len(d["available_operations"])==count
            assert d["operations_status"]=="complete"
            if new:
                assert j["cache"]["advice"]["cargo_checks"]==count
        return j,ms
    target=Path(pair[1]["CARGO_TARGET_DIR"])
    if mode!="cold":
        invoke("prime")
    if mode=="native":
        flags+=["--cold"]
    before=footprint(target)
    if mode=="cold":
        assert not before
    doc,ms=invoke("measure")
    after=footprint(target)
    cache=doc["cache"]
    if name=="success":
        if mode=="hot":
            assert cache["reused"] and not cache["executed"]
        else:
            assert cache["executed"] and not cache["reused"]
    native=target/"core/v1/native"
    leftovers=[p.name for p in native.iterdir()] if native.is_dir() else []
    debris=[p.name for p in pair[0].parent.glob(".core-preview-*")]
    qty=lambda values:sum(s[0] for s in values)
    record=dict(ms=ms,executed=cache["executed"],reused=cache["reused"],
                written=qty(s for path,s in after.items() if before.get(path)!=s),
                total=qty(after.values()),delta=qty(after.values())-qty(before.values()),
                advice=cache.get("advice"),diagnostic_bytes=len(canonical(doc["diagnostics"])),
                leftovers=leftovers,preview=debris)
    line("samples",dict(id=key,**record))
    assert not debris
    if new:
        assert not leftovers
    return record


def measure(name,mode,batch,offset):
    key=f"G5.{name}.{mode}.{batch}"
    event("G5",series=key)
    spec,count=workload(name)
    rows=[]
    for i in range(9):
        order=["baseline","candidate"]
        if (i+offset)%2:
            order.reverse()
        row=dict(id=key,index=i,order=order)
        for role in order:
            with tempfile.TemporaryDirectory(prefix="m4-perf-") as scratch:
                sample_id=f"{key}.{i}.{role}"
                pair=trial.create(Path(scratch).resolve(),sample_id,spec,compile_first=False)
                row[role]=sample(pair,sample_id,mode,name,role=="candidate",count)
        rows.append(row)
        line("pairs",row)
    def summary(role):
        vals=[r[role] for r in rows]
        times=[r["ms"] for r in vals]
        return dict(minimum=min(times),maximum=max(times),median=median(times),
                    bytes=median(r["written"] for r in vals),size=median(r["total"] for r in vals),
                    residue=sum(bool(r["leftovers"] or r["preview"]) for r in vals))
    a,b=summary("baseline"),summary("candidate")
    diff=b["median"]-a["median"]
    pct=100*diff/a["median"]
    s=dict(id=key,baseline=a,candidate=b,ms=diff,percent=pct,over=diff>100 and pct>20)
    line("performance",s)
    return s


def execute():
    first=None
    for k,name in enumerate(("success","single","multiple","none")):
        for n,mode in enumerate(("cold","native","hot")):
            r=measure(name,mode,1,k+n)
            if name=="success" and mode=="hot":
                first=r
    second=measure("success","hot",2,1)
    assert first and not (first["over"] and second["over"]),"G5 repeated warm regression"
    event("G5 done",pairs=117)
