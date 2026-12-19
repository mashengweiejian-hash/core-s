"""Public M1 development controls. Reuse the pre-existing native/cold oracle."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_m2a import SAFE, Suite


def exercise(s):
    def run(name, body, expected="PASS", signature="x:u8,d:u8", *, defs="", **kw):
        src = defs + SAFE + "pub fn run(" + signature + "){" + body + "}"
        return s.case(name, src, expected, **kw)

    for n in (24, 25, 29, 64, 256):
        code = "if x<10 && d<10{"+"let _=x+d;"*n+"}"
        run("old-"+str(n), code, "PASS" if n==24 else "UNKNOWN",
            reason=None if n==24 else "DYNAMIC_LIMIT")
        run("repeat-"+str(n),code,rules="v0.4",fresh=n==29)
    for n in (24,25):
        code = "if x<10 && d<10{"+''.join("let _=(x+"+str(i)+")+d;" for i in range(n))+"}"
        run("shift-"+str(n),code,"PASS" if n==24 else "UNKNOWN",rules="v0.4",
            reason=None if n==24 else "DYNAMIC_LIMIT")

    def pair(name, guard, warm, good, bad, signature="x:u8,d:u8", defs=""):
        for suffix,stmt,code in [("-safe",good,"PASS"),("-risk",bad,"PANIC")]:
            run(name+suffix, "if "+guard+"{"+warm*29+stmt+"}", code, signature,
                defs=defs, rules="v0.4",reason="OVERFLOW" if code=="PANIC" else None)

    plus = "let _=x+d;"
    small = "x<10 && d<10"
    pair("lhs",small,plus,"x=1;"+plus,"x=255;"+plus,"mut x:u8,d:u8")
    pair("rhs",small,plus,"d=5;"+plus,"d=255;"+plus,"x:u8,mut d:u8")
    pair("branch",small,plus,"if b{x=1;}"+plus,"if b{x=255;}"+plus,"mut x:u8,d:u8,b:bool")
    pair("reverse","x>d","let _=x-d;","let _=x-d;","let _=d-x;")
    pair("subtract",small,plus,"let _=d+x;","let _=x-d;")
    pair("negative","x<5 && x>0 && d<0 && d> -5",plus,"d=1;"+plus,"d=127;"+plus,"x:i8,mut d:i8")
    pair("wrap","x>253 && d>2","let _=x.wrapping_add(d);","let _=x.wrapping_add(d);",plus)
    pair("saturate","x>253 && d>2","let _=x.saturating_add(d);","let _=x.saturating_add(d);",plus)
    defs="pub struct Child{n:u8} pub struct Root{inner:Child} fn set(c:&mut Child){c.n=255;}"
    for name,bad in [("parent","s.inner=Child{n:255};"),("callee","set(&mut s.inner);")]:
        expr="let _=s.inner.n+d;"
        pair(name,"s.inner.n<10 && d<10",expr,"s.inner.n=2;"+expr,bad+expr,
             "s:&mut Root,d:u8", defs)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        exercise(Suite(Path(work)))
    print("32/32 ordinary Cargo, incremental and cold controls")
