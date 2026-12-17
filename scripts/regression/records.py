"""Direct and transitive checks of the narrow mutable-record L1 extension."""
from pilot import launch
CASES=[
    ("direct", "c.bit = 1; if c.bit == 1 { return Ok(()); } panic!()",0,"PASS",None),
    ("write-through", "mark(c); if c.bit == 1 { return Ok(()); } panic!()",0,"PASS",None),
    ("changed-callee","mark(c); if c.bit == 1 { return Ok(()); } panic!()",1,"REJECT","EXPLICIT_PANIC"),
    ("saved-field","let saved=c.bit; c.bit = 0; if saved == 1 { panic!(); } Ok(())",1,"REJECT","EXPLICIT_PANIC"),
    ("guarded","if c.bit < 255 { c.bit = c.bit + 1; } Ok(())",0,"PASS",None),
    ("overflow","c.bit = c.bit + 1; Ok(())",1,"REJECT","OVERFLOW"),
    ("stored-alias","let other=c; other.bit=2; Ok(())",2,"UNKNOWN","STORED_ALIAS"),
    ("nested","Ok(())",2,"UNKNOWN","RECORD_FIELD"),
]
def run(r):
    for name,body,rc,status,cause in CASES:
        extra="pub struct Nested{pub x:u8}" if name=="nested" else ""
        ty="Nested" if extra else "u8"
        if extra:helper=""
        else:helper="fn mark(c:&mut Cell){ c.bit="+("2" if name=="changed-callee" else "1")+"; }"
        (r.cwd/"src/lib.rs").write_text(extra+"pub struct Cell{pub bit:"+ty+"}"+helper+"""
#[core_contracts::contract(no_alloc,no_panic,ensures(on_err,unchanged(c)))]
pub fn press(c:&mut Cell,key:u8)->Result<(),u8>{"""+body+"}")
        check=r.call(name,"check",rc=rc,status=status)
        assert check==r.call(name+"-cold","check","--cold",rc=rc,status=status)
        if cause:
            assert any(d["reason"]==cause for d in check["diagnostics"]),check
            v=r.verify(name+"-gate","latch::press",rc,status)
            assert v["l2"]["status"]=="NOT_RUN"
    r.export("records")
if __name__=="__main__":
    launch("latch-demo",run)
