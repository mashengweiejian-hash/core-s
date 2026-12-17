"""Real dependency rename + public resource transfer, through Cargo subcommand."""
import tempfile,json,sys
from pathlib import Path
from replay import Runner

PROVIDER = """pub enum Mode { Active, Ended }
#[core_contracts::contract(resource(state = mode, initial = Active, terminal(Ended)))]
pub struct Permit { mode: Mode }
#[core_contracts::contract(no_alloc, no_panic, must_consume(p))]
pub fn finish(mut p: Permit, b: bool) -> Result<(),u8> {
    p.mode = Mode::Ended;
    Ok(())
}
"""
CALLER = """use meter::scale::Permit as Key;
use meter::scale::finish as settle;
#[core_contracts::contract(no_alloc, no_panic, must_consume(k))]
pub fn exit(k: Key, b: bool) -> Result<(),u8> {
    settle(k, b)?;
    Ok(())
}
"""

def run():
    if not __debug__:
        raise RuntimeError("Enable assertions")
    rows=[]
    with tempfile.TemporaryDirectory(prefix="edges-") as tmp:
        r=Runner(Path(tmp).resolve())
        r.write("front/src/lib.rs",CALLER)
        for name,replacement,rc,code in [
                ("valid",PROVIDER,0,"PASS"),
                ("missing transfer promise",PROVIDER.replace(", must_consume(p)",""),2,"UNKNOWN"),
                ("unpaid error",PROVIDER.replace("p.mode =", "if b {return Err(9);} p.mode ="),1,"MUST_EXIT"),
                ("panic before release",PROVIDER.replace("p.mode =", "if b {panic!();} p.mode ="),1,"PANIC"),
                ("restore",PROVIDER,0,"PASS")]:
            r.write("backend/src/scale.rs",replacement)
            o=r.core(rc)
            issues=[d for d in o["diagnostics"] if d["severity"]!="warning"]
            if rc:
                assert any(d["code"]==code and d["path"][:2]==[
                    "units_front::exit","units_backend::scale::finish"] for d in issues),o
            else:
                assert not issues and o["coverage"]["checked"]==2
            rows.append(dict(test=name,binary_sha256=r.digest,status=o["status"],issues=issues))
        print("5 cross-crate controls passed",r.digest)
    Path(sys.argv[1]).write_text(json.dumps(rows,indent=2)+"\n")

if __name__=="__main__":
    run()
