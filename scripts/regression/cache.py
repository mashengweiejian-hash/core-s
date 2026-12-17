"""07.3 adversarial transitions. No input labels are visible to the binary."""
import argparse
import os
import json
from pathlib import Path
import subprocess
import tempfile

from differential import Matrix,digest
from edges import CALLER, PROVIDER
from replay import FRONT, ROOT, SCALE

A="#[core_contracts::contract(no_alloc)]\n"
B=A.replace("no_alloc","no_alloc, no_panic")
BODY=(ROOT/"demo"/SCALE).read_text()
CLIENT=(ROOT/"demo"/FRONT).read_text()+f"""
{A}pub fn relay(n:u32)->u32{{sample(n)}}
{A}pub fn independent(n:u32)->u32{{n}}
"""
HEAP="*::std::boxed::Box::new(n)"
BAD=BODY.replace("    n\n","    "+HEAP+"\n")
BACK="units_backend::scale::"
READ=BACK+"read"
CONVERT=BACK+"convert"
S="units_front::sample"
TOP="units_front::relay"
OTHER="units_front::independent"
ALL=[READ,S,TOP,OTHER]
HITS={k:"footprint" for k in ALL}
STABLE={S:"interface",TOP:"interface",OTHER:"footprint"}
FLAG=["--features","units-backend/hot"]

def changes(r):
    r.write(FRONT,CLIENT)
    r.pair("initial",mode="empty",run=ALL)
    initial=r.last
    r.pair("identical",mode="same",run=[],hits=HITS)
    q=r.probe("query",READ,snap=initial)
    assert q["evidence"]=="verified" and q["declared"]["no_alloc"]
    assert q["calls"]==[CONVERT] and q["exits"]==[dict(exit="normal",discharged=[],evidence="static_path")]
    leaf=r.probe("query","convert")
    assert leaf["evidence"]=="contextual" and leaf["declared"] is None
    v=r.probe("impact",CONVERT,snap=initial)
    assert v["direct"]==[READ] and sorted(v["indirect"])==sorted([S,TOP])
    assert v["body_change_recheck"]==[READ] and set(v["interface_revalidation"])=={S,TOP}
    r.probe("query",READ,"STALE","s_bad")
    r.probe("impact","convert","STALE","s_bad")
    r.write(SCALE,"// 移动字节位置 🦀\n"+BODY)
    r.pair("span-only",mode="changed",run=[],hits=HITS)
    moved=r.probe("query","read",snap=r.last)
    assert moved["span"]["start"]==q["span"]["start"]+len("// 移动字节位置 🦀\n".encode())
    assert moved["interface"]==q["interface"]
    renamed=BODY.replace("convert","decode")
    r.write(SCALE,renamed)
    r.probe("impact","convert","STALE",r.last)
    c=r.pair("private-rename",mode="changed",run=[READ],hits=STABLE)
    assert c["invalidated"][CONVERT]=="removed" and c["visited"]==sorted([READ,BACK+"decode"])
    r.probe("query",CONVERT,"NOT_FOUND")
    r.probe("impact",CONVERT,"NOT_FOUND")
    assert r.probe("impact","decode")["last_change"]==c
    r.write(SCALE,renamed.replace("    n\n","    n.wrapping_add(3)\n"))
    r.pair("private-body",run=[READ],hits=STABLE)
    r.write(SCALE,renamed.replace("decode(n)","decode(n).wrapping_sub(2)"))
    r.pair("public-body",run=[READ],hits=STABLE)
    r.write(SCALE,renamed.replace("read","take"))
    r.write(FRONT,CLIENT.replace("::read","::take"))
    c=r.pair("public-rename-and-rebind",run=[S,BACK+"take"],hits={TOP:"interface",OTHER:"footprint"})
    assert c["invalidated"][READ]=="removed"
    r.probe("query",READ,"NOT_FOUND")
    assert r.probe("impact","take")["direct"]==[S]
    r.write(SCALE,BODY)
    r.pair("dangling-rename",1,"E0432")
    r.write(FRONT,CLIENT)
    r.pair("recover-binding",mode="revoked",run=ALL)
    mtime_source=BODY.replace("    n\n","    1u32\n")
    r.write(SCALE,mtime_source)
    r.pair("same-length-control")
    path=r.demo/SCALE
    before=path.stat()
    r.write(SCALE,mtime_source.replace("1u32","true"))
    os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert path.stat().st_mtime_ns==before.st_mtime_ns and path.stat().st_size==before.st_size
    r.pair("restored-mtime",1,"E0308",mode="changed")
    r.write(SCALE,BODY)
    r.pair("restore-mtime",mode="revoked",run=ALL)
    r.write(SCALE,BAD)
    r.probe("query",READ,"STALE",initial)
    r.pair("false-promise",1,"ALLOC",run=[READ,S,TOP],hits={OTHER:"footprint"})
    r.probe("query",READ,"REJECT",rc=1)
    r.probe("impact",READ,"REJECT",rc=1)
    r.write(SCALE,BODY)
    r.pair("restore-after-reject",mode="revoked",run=ALL)
    r.write(SCALE,BODY.replace(A,""))
    r.pair("contract-removed",2,"MISSING_CONTRACT",run=[S,TOP])
    r.probe("query",S,"UNKNOWN")
    r.write(SCALE,BODY.replace(A,B))
    r.write(FRONT,CLIENT.replace(A,B))
    r.pair("double-promise",mode="revoked")
    r.write(SCALE,BODY)
    r.pair("weaken-no-panic",2,"MISSING_CONTRACT")
    r.write(FRONT,CLIENT)
    r.pair("restore-client")
    r.write(FRONT,"mod meter {pub mod scale {pub fn read(n:u32)->u32{"+HEAP+"}}}\n"+CLIENT)
    r.pair("shadow-module",2,"SHADOWED_NAME")
    r.write(FRONT,CLIENT+"\npub fn read(n:u32)->u32{"+HEAP+"}\n")
    r.pair("same-leaf-unreachable")
    assert len(r.probe("query","read","AMBIGUOUS")["candidates"])==2
    assert r.probe("query","units_front::read")["evidence"]=="unverified"
    assert r.probe("query",S)["calls"]==[READ]
    r.write(FRONT,CLIENT.replace("use meter::scale::read as fetch;","use crate::alt::read as fetch;")
            +"\nmod alt {pub fn read(n:u32)->u32{"+HEAP+"}}\n")
    r.pair("same-name-rebind",2,"MISSING_CONTRACT")
    r.write(SCALE,f"{A}pub fn flag(n:u32)->bool{{false}}")
    r.write(FRONT,f"""{A}pub fn relay(n:u32)->bool{{meter::scale::flag(n)}}
{A}pub fn observe(n:u32)->u32{{if relay(n){{{HEAP}}}else{{n}}}}""")
    r.pair("observed-safe")
    r.write(SCALE,f"{A}pub fn flag(n:u32)->bool{{true}}")
    r.pair("observed-result-changed",1,"ALLOC",run=[BACK+"flag","units_front::observe"],hits={TOP:"interface"})
    r.write(FRONT,CALLER)
    paid=PROVIDER.replace("    Ok(())","    if b { return Err(1); }\n    Ok(())")
    r.write(SCALE,paid)
    r.pair("resource-verified")
    result=r.probe("query","finish")
    assert {v["exit"] for v in result["exits"]}=={"Ok","Err"}
    assert all(v["discharged"]==["p"] for v in result["exits"])
    r.write(SCALE,paid.replace(", must_consume(p)",""))
    r.pair("weaken-must-consume",2,"MISSING_CONTRACT")
    r.write(SCALE,paid)
    r.pair("restore-resource")
    r.write(SCALE,paid.replace("p.mode =","if b {return Err(9);} p.mode ="))
    r.pair("unpaid-exit",1,"MUST_EXIT",run=[BACK+"finish","units_front::exit"])
    r.write(FRONT,CLIENT)
    r.write(SCALE,BODY)

def environments(r):
    toml=r.demo/"backend/Cargo.toml"
    lock=r.demo/"Cargo.lock"
    data=toml.read_text()
    toml.write_text(data+'\n[features]\nhot=[]\n')
    r.write(SCALE,'#[cfg(not(feature="hot"))]\n'+BODY+
            '#[cfg(feature="hot")]\n'+A+'pub fn read(n:u32)->u32{'+HEAP+'}\n')
    r.pair("feature-off")
    r.flags=FLAG
    r.probe("query",READ,"STALE",r.last)
    r.pair("feature-on",1,"ALLOC",mode="configuration")
    r.flags=["--no-default-features"]
    r.pair("feature-off-explicit",mode="revoked")
    r.flags=["--all-features"]
    r.pair("all-features",1,"ALLOC",mode="configuration")
    r.flags=[]
    r.write(SCALE,BODY)
    r.pair("settings-base")
    old=r.last
    r.flags=["--profile","release"]
    r.pair("profile",mode="configuration")
    r.flags=["--target",next(x[6:] for x in subprocess.check_output(["rustc","-vV"],text=True).splitlines() if x.startswith("host: "))]
    r.pair("target",mode="configuration")
    r.flags=["-p","units-backend"]
    r.pair("package-scope",mode="configuration",run=[READ])
    r.probe("query",S,"NOT_FOUND")
    r.flags=["-p","units-front"]
    r.pair("dependency-scope",mode="configuration",run=ALL)
    r.flags=[]
    r.pair("workspace-again",mode="configuration")
    assert r.last==old
    r.env["RUSTFLAGS"]="--cfg core_experiment"
    r.pair("cfg",mode="configuration")
    del r.env["RUSTFLAGS"]
    r.pair("cfg-reset",mode="configuration")
    assert r.last==old
    lock.write_text(lock.read_text()+"\n# lock input\n")
    r.pair("lock-only",mode="configuration")
    toml.write_text(toml.read_text()+"\n# manifest input\n")
    r.pair("manifest-only",mode="configuration")
    toml.write_text(toml.read_text().replace('version = "0.1.0"','version = "0.2.0"'))
    r.command(["generate-lockfile","--offline"])
    assert 'name = "units-backend"\nversion = "0.2.0"' in lock.read_text()
    r.pair("dependency-version",mode="configuration",run=ALL)
    alias=r.demo/"front/Cargo.toml"
    alias.write_text(alias.read_text().replace("meter =","counter ="))
    r.write(FRONT,CLIENT.replace("meter::","counter::"))
    r.pair("dependency-alias",mode="configuration",run=ALL)
    assert r.probe("query",S)["calls"]==[READ]
    toml.write_text(toml.read_text()+'\n[lib]\nname="new_units"\n')
    r.pair("lib-identity",mode="configuration")
    assert r.probe("query",S)["calls"]==["new_units::scale::read"]
    r.probe("query",READ,"NOT_FOUND")

def failures(r):
    good=r.state.read_bytes()
    r.state.write_bytes(good[:73])
    r.pair("truncated",mode="corrupt")
    obj=json.loads(good)
    obj["payload"]["database"]["ledger"]["roots"].clear()
    r.state.write_text(json.dumps(obj))
    r.pair("valid-json-corruption",mode="corrupt")
    # A well-framed state from a different rule version must not be a hit.
    obj=json.loads(good)
    obj["payload"]["binding"]["tools"]["rules"]="other-version"
    canonical=json.dumps(obj["payload"],separators=(",",":"),ensure_ascii=False,sort_keys=True).encode()
    obj["sha256"]=digest(canonical)
    r.state.write_text(json.dumps(obj))
    r.pair("rules-drift",mode="configuration")
    r.interrupted_commit()
    r.pair("partial-write-recovery",mode="interrupted")
    r.interrupted_commit()
    r.write(SCALE,BAD)
    r.pair("partial-write-then-violation",1,"ALLOC",mode="interrupted")
    r.write(SCALE,BODY)
    r.pair("revocation-recovery",mode="revoked")
    r.write(SCALE,BAD)
    r.state.write_bytes(good)
    r.pair("intact-older-generation",1,"ALLOC",mode="changed")
    r.write(SCALE,BODY)
    r.pair("final",mode="revoked")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--quick",action="store_true",help="development only, share native Cargo artifacts")
    opts=p.parse_args()
    if not __debug__ or opts.dest.resolve()==(ROOT/"results").resolve():
        raise RuntimeError("enable asserts and choose a new results directory")
    with tempfile.TemporaryDirectory(prefix="semantic-") as tmp:
        r=Matrix(Path(tmp).resolve(),opts.quick)
        changes(r)
        environments(r)
        failures(r)
        r.export(opts.dest)
        print(len(r.rows),"pairs,",len(r.probes),"agent probes,",len(r.events),"interruptions")
if __name__=="__main__":
    main()
