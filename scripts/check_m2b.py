"""M2b public development cases. Use the M2a compile/cold harness unchanged."""
from pathlib import Path
import tempfile

from check_m2a import GO, PAY, RESOURCE, SAFE, Suite
from e2e import require

NEST = """pub struct Cell{ n:u8, sibling:u8 }
pub struct Data{ inner:Cell, extra:u8 }
"""
START = NEST + SAFE + "pub fn run(s:&mut Data,d:u8,flag:bool){"
INC = "s.inner.n += 1;"
RESET = "s.inner=Cell{n:255,sibling:0};"
GUARD = "if s.inner.n<255 {"
ADD = SAFE + "pub fn run(x:u8,d:u8){"
SIGNED = SAFE + "pub fn run(x:i8,d:i8){"
PROP = SAFE + "pub fn run(x:Option<u8>)->Result<u8,u8>{Ok(x.ok_or(5)?)}"
WIDEN = SAFE + "pub fn run(x:Option<u8>)->Result<u8,u16>{Ok(x.ok_or(5u8)?)}"


def places(suite):
    case = suite.case

    def test(name, body, code="PASS", helper="", **kw):
        case(name, helper+START+body+"}", code, **kw)

    test("bounded", GUARD+INC+"}", fresh=True)
    test("plain", INC, "PANIC", reason="OVERFLOW")
    test("guard-add", "if d<=255-s.inner.n {s.inner.n+=d;}")
    test("guard-sub", "if s.inner.n>=d {s.inner.n-=d;}")
    test("underflow", "s.inner.n-=d;", "PANIC")
    test("child", GUARD+"s.inner.n=255;"+INC+"}", "PANIC")
    test("dad", GUARD+RESET+INC+"}", "PANIC", fresh=True)
    test("whole", GUARD+"*s=Data{inner:Cell{n:255,sibling:0},extra:0};"+INC+"}", "PANIC")
    test("branch", GUARD+"if flag {"+RESET+"}"+INC+"}", "PANIC")
    test("early", "if flag{return;}"+GUARD+INC+"}")
    test("sibling", GUARD+"s.inner.sibling=d;s.extra=0;"+INC+"}")
    test("saved", "let before=s.inner.n;if before<255{"+RESET+"let _=before+1;}")
    test("subtree-sibling", "if s.inner.sibling<255{set(&mut s.inner);s.inner.sibling+=1;}",
         "PANIC", "fn set(c:&mut Cell){*c=Cell{n:0,sibling:255};}")
    test("versioned-child", GUARD+"let old=s.inner.n;s.inner.n=d;if old==0{"+INC+"}}", "PANIC")
    test("checked-preserves", "let old=s.inner.n;if let Some(n)=old.checked_add(d){s.inner.n=n;}"
         "else if s.inner.n!=old{panic!()}")
    test("snapshot-rhs", "s.inner.n=0;s.inner.sibling=255;"
         "s.inner=Cell{n:s.inner.sibling,sibling:s.inner.n};s.inner.sibling+=1;")
    test("param", GUARD+"set(s);"+INC+"}", "PANIC", "fn set(x:&mut Data){x.inner.n=255;}")
    test("subtree", GUARD+"set(&mut s.inner);"+INC+"}", "PANIC",
         "fn set(x:&mut Cell){*x=Cell{n:255,sibling:1};}")
    test("leaf", GUARD+"set(&mut s.inner.n);"+INC+"}", "PANIC", "fn set(x:&mut u8){*x=255;}")
    test("two-mut", GUARD+"set(&mut s.extra,&mut s.inner.sibling);"+INC+"}",
         helper="fn set(x:&mut u8,y:&mut u8){*x=0;*y=1;}")
    rhs = "fn next(x:&mut Data)->u8{x.extra+=1;x.inner.n=0;1}"
    test("rhs-first", "s.extra=0;s.inner.n=255;s.inner.n+=next(s);"
         "if s.extra!=1 || s.inner.n!=1{panic!()}", helper=rhs, fresh=True)
    test("rhs-clobber", "s.extra=0;s.inner.n=0;s.inner.n+=next(s);", "PANIC",
         rhs.replace(".n=0", ".n=255"))
    test("stored-mut", "let other=&mut s.inner.n;*other+=1;", "UNKNOWN", reason="STORED_ALIAS")
    test("unstable", "pick(s).n+=1;", "UNKNOWN", "fn pick(s:&mut Data)->&mut Cell{&mut s.inner}",
         reason="ASSIGN_TARGET")
    test("unsupported-op", "s.inner.n *= 2;", "UNKNOWN")
    test("error-writes", "if change(s,flag).is_err(){"+INC+"}", "PANIC",
         "fn change(s:&mut Data,b:bool)->Result<(),u8>{s.inner.n=255;if b{Err(1)}else{Ok(())}}")
    case("deep", "pub struct Root{data:Data}"+NEST+SAFE+
         "pub fn run(x:&mut Root){if x.data.inner.n>0{x.data.inner.n-=1;}}")


def numbers(case):
    def test(name, body, code="PASS", start=ADD, **kw):
        case(name, start+body+"}", code, **kw)

    test("add", "let _=x+d;", "PANIC", reason="OVERFLOW")
    test("sub", "let _=x-d;", "PANIC")
    test("safe-add", "if x<=u8::MAX-d{let _=x+d;}", fresh=True)
    test("off-one", "if d>0 && x<=u8::MAX-d+1{let _=x+d;}", "PANIC")
    test("safe-sub", "if x>=d {let _=x-d;}")
    test("bounded-rect", "if x<128 && d<128 {let _=x+d;}")
    test("sign-guard", "if d>0 && x<=i8::MAX-d || d<0 && x>=i8::MIN-d {let _=x+d;}", start=SIGNED)
    test("sign-sub", "if d>0 && x>=i8::MIN+d || d<0 && x<=i8::MAX+d {let _=x-d;}", start=SIGNED)
    test("miss-lower", "if d<0 {let _=x+d;}", "PANIC", SIGNED)
    test("checked-repeat", "if x.checked_add(d).is_some(){let _=x+d;}")
    test("checked-sub", "if x.checked_sub(d).is_some(){let _=x-d;}")
    test("checked-mono", "if let Some(y)=x.checked_add(d){if y<x || y<d{panic!()}}")
    test("checked-cancel", "if let Some(y)=x.checked_add(d){if y-d!=x{panic!()}}")
    test("checked-strict", "if let Some(y)=x.checked_add(d){if y<=x{panic!()}}", "PANIC")
    test("checked-signed", "if let Some(y)=x.checked_add(d){if y<x{panic!()}}", "PANIC", SIGNED)
    test("after-sign-test", "if let Some(y)=x.checked_add(d){if d>0 && y<=x{panic!()}}", start=SIGNED)
    test("checked-failure", "if x.checked_sub(d).is_none() && x>=d {panic!()}")
    test("failure-no-green", "if x.checked_add(d).is_none(){let _=x+d;}", "PANIC")
    test("wrap", "if x.wrapping_add(d)<x{panic!()}", "PANIC")
    test("wrap-sub", "if x.wrapping_sub(d)>x{panic!()}", "PANIC")
    test("sat", "if d>0 && x.saturating_add(d)<=x{panic!()}", "PANIC")
    test("sat-sign", "if x.saturating_sub(d)>x{panic!()}", "PANIC", SIGNED)
    test("no-fixed-edge", "if let Some(y)=x.checked_add(d){if y==x && d==0{panic!()}}", "PANIC")
    test("replace-operand", "if x.checked_add(d).is_some(){d=255;let _=x+d;}", "PANIC",
         ADD.replace(",d:", ",mut d:"))
    test("replace-base", "if x.checked_add(d).is_some(){x=255;let _=x+d;}", "PANIC",
         ADD.replace("(x:", "(mut x:"))
    test("discarded", "let _=x.checked_add(d);", "UNKNOWN", reason="NON_CONSTANT_OFFSET")
    test("sum-limit", "if x<10 && d<10 {"+"let _=x+d;"*25+"}", "UNKNOWN", reason="DYNAMIC_LIMIT")


def conversions(case):
    case("same", PROP)
    case("unsigned", WIDEN, fresh=True)
    case("signed", WIDEN.replace("u16", "i16").replace("5u8", "-5i8"))
    case("mixed-sign", WIDEN.replace("u16", "i16"))
    case("typed-param", WIDEN.replace("x:Option", "e:u8,x:Option").replace("5u8", "e"))
    case("lazy", WIDEN.replace("ok_or(5u8)", "ok_or_else(||5u8)"))
    case("same-parameter", SAFE+"pub fn run(x:Result<u8,u8>)->Result<u8,u8>{Ok(x?)}")
    case("local-call", "fn child()->Result<(),u8>{Err(255)}"+
         SAFE+"pub fn run()->Result<(),u16>{child()?;Ok(())}")
    case("payload-width", "fn child(x:Option<u8>)->Result<u8,u16>{Ok(x.ok_or(255u8)?)}"+
         SAFE+"pub fn run(x:Option<u8>){if let Err(e)=child(x){let _=e+1;}}")
    case("error-after-write", NEST+"fn edit(s:&mut Data,x:Option<u8>)->Result<(),u16>{"
         "s.inner.n=255;x.ok_or(7u8)?;s.inner.n=0;Ok(())}"+
         SAFE+"pub fn run(s:&mut Data,x:Option<u8>){if edit(s,x).is_err(){"+INC+"}}", "PANIC")
    start = RESOURCE+"pub fn run(mut t:Ticket,x:Option<u8>)->Result<(),u16>{"
    step = "x.ok_or(5u8)?;"
    case("widen-safe", start+PAY+step+"Ok(())}")
    case("widen-leak", start+step+PAY+"Ok(())}", "MUST_EXIT", trace=("?@", "Err"), fresh=True)
    case("identity-leak", start.replace("u16", "u8")+step+PAY+"Ok(())}", "MUST_EXIT")
    case("rhs-short-circuit", NEST+
         "fn attempt(s:&mut Data,x:Option<u8>)->Result<(),u16>{"
         "s.inner.n=0;s.inner.n+=x.ok_or(7u8)?;Ok(())}"+
         SAFE+"pub fn run(s:&mut Data,x:Option<u8>){if attempt(s,x).is_err() && s.inner.n!=0{panic!()}}")
    case("widen-call-leak", "fn src(x:Option<u8>)->Result<u8,u8>{x.ok_or(9)}"+
         start+"src(x)?;"+PAY+"Ok(())}", "MUST_EXIT", trace=("?@", "Err"))
    case("opaque-param", SAFE+"pub fn run(x:Result<(),u8>)->Result<(),u16>{x?;Ok(())}",
         "UNKNOWN", reason="ERROR_CONVERSION")
    case("ambiguous", WIDEN.replace("u16","i64").replace("5u8","5"), "UNKNOWN", reason="ERROR_CONVERSION")
    case("effectful", "fn value()->u8{panic!()}"+PROP.replace("(5)", "(value())"),
         "UNKNOWN", reason="ERROR_CONVERSION")
    case("custom-from", "pub enum Bad{Error} impl From<u8> for Bad{fn from(_:u8)->Self{panic!()}}"+
         WIDEN.replace("u16","Bad"), "UNKNOWN", reason="UNSUPPORTED_IMPL")
    case("unsupported-bool", WIDEN.replace("5u8","true"), "UNKNOWN", reason="ERROR_CONVERSION")
    case("shadow", SAFE+"pub fn run(x:Result<(),u8>)->Result<(),u8>{let x=x;x?;Ok(())}",
         "UNKNOWN", reason="ERROR_CONVERSION")


def invalidation(suite):
    src = START+GUARD+"edit(&mut s.inner);"+INC+"}}"
    change = suite.trial.src.with_name("write.rs")
    src = "mod write;use crate::write::edit;"+src
    a = "use crate::Cell;"+SAFE+"pub fn edit(x:&mut Cell){x.sibling=255;}"
    change.write_text(a)
    good, _ = suite.case("dep-sibling", src, fresh=True)
    _, stats = suite.case("dep-warm", src)
    require(GO in stats["reused"], stats)
    change.write_text(a.replace("sibling=255", "n=255"))
    _, stats = suite.case("dep-target", src, "PANIC", fresh=True)
    require(GO in stats["executed"] and stats["invalidated"][GO] == "dependency", stats)
    trial = suite.trial
    require(trial.core("query", GO, "--snapshot", good["snapshot"], rc=2)["status"] == "STALE", "old proof")
    change.write_text(a)
    suite.case("dep-restored", src)


def main(folder):
    suite = Suite(folder)
    for old in ["v0.1", "v0.2"]:
        for label, src in [("write", START+GUARD+INC+"}}"), ("checked",
                ADD+"if let Some(y)=x.checked_add(d){let _=y;}}"), ("try", PROP), ("wide", WIDEN)]:
            suite.case("legacy-"+label, src, "UNKNOWN", rules=old)
    places(suite)
    numbers(suite.case)
    conversions(suite.case)
    invalidation(suite)
    require(dict(suite.count) == dict(empty=8, legacy=8, PASS=36, PANIC=29,
                                     UNKNOWN=11, MUST_EXIT=3), suite.count)
    print("M2b PASS", dict(suite.count))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        main(Path(root).resolve())
