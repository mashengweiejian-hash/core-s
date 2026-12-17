"""Separate post-build domain. The one-step failure is a deliberate distractor."""
from pilot import launch,replace

def run(r):
    src=r.cwd/"src/lib.rs"
    adapter=r.cwd/"tests/core_verify.rs"
    manifest=r.cwd/"Cargo.toml"
    base=src.read_text()
    target=adapter.read_text()
    toml=manifest.read_text()
    r.cargo("test","--frozen")
    src.write_text(replace(base,"    if key != 1 {","""    if cell.bit==1 && key==0 {return Ok(());}
    if key==2 {cell.bit=1; return Err(8);}
    if key != 1 {"""))
    bad=r.cargo("test","--frozen",rc=101)
    assert "assertion" in bad.stderr
    ce,small=r.capture("two-causes","latch::press",2)
    record=r.rows["two-causes"]["response"]["l2"]["counterexample"]
    assert record["shrink"]["different_roots_skipped"]>=1
    assert small["sequence"]==[dict(op=0,args=[1]),dict(op=0,args=[0])]
    assert "eq (key" in small["failure"]["root"]["rule"]
    src.write_text(base)
    r.replay_fixed("repaired",ce)
    ok=r.verify("clean","latch::press")
    assert ok["l2"]["attempts"]==295 and len(ok["l2"]["clause_hits"])==2
    r.cargo("test","--frozen")
    def blocked(key,cause,source):
        adapter.write_text(source)
        v=r.verify(key,"latch::press",2,"UNKNOWN")
        assert v["l2"]["reason"]==cause,v
    blocked("no-error-coverage","UNEXERCISED_CLAUSE",replace(target,"[[0,1,2]]","[[1]]"))
    blocked("missing-key","MISSING_PROJECTION",replace(target,'"key":{key}','"wrong":{key}'))
    blocked("misbound","UNBOUND_ADAPTER",replace(target,"latch::press","other::press"))
    blocked("adapter-timeout","VERIFY_TIMEOUT",'fn main(){std::thread::sleep(std::time::Duration::from_secs(12));}')
    blocked("no-trace","INCOMPLETE_SEQUENCE",replace(target,'println!("[{}]", rows.join(","));','println!("[]");'))
    adapter.rename(r.cwd/"observe.fixture")
    manifest.write_text(toml.split("[[test]]")[0])
    assert r.verify("no-adapter","latch::press",2,"UNKNOWN")["l2"]["reason"]=="NO_ADAPTER"
    (r.cwd/"observe.fixture").rename(adapter)
    manifest.write_text(toml)
    adapter.write_text(target)
    assert r.call("bad-id","replay","../record",rc=2,status="UNKNOWN")["l2"]["reason"]=="INVALID_CE_ID"
    r.verify("restored","latch::press")
    r.measure("end")
    assert not list(r.native.iterdir())
    r.export("portability")

if __name__=="__main__":
    launch("latch-demo",run)
