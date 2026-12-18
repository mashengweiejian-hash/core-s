"""M2c public development fixtures. Every case builds and compares warm and cold JSON."""
from pathlib import Path
import tempfile

from check_m2a import GO, PAY, RESOURCE, SAFE, Suite
from e2e import require


def scan(test="w[0] == 13 && w[1] == 10", width="2", *, params="", ty="[u8]", prefix="", arg="w"):
    return (SAFE + f"pub fn run(x:&{ty}{params})->bool{{{prefix}"
            f"x.windows({width}).any(|{arg}| {test})}}")


def windows(s):
    case = s.case
    for version in ("v0.1", "v0.2"):
        case("legacy-window", scan(), "UNKNOWN", rules=version, reason="UNSUPPORTED_EXPRESSION")
        case("legacy-zero", scan(width="0"), "UNKNOWN", rules=version)
    proof, _ = case("two", scan(), fresh=True)
    _, stats = case("warm", scan())
    require(GO in stats["reused"], stats)
    case("last-outside", scan("w[2] == 10"), "PANIC", reason="OUT_OF_BOUNDS",
         trace=(GO, "windows(2)"), fresh=True)
    require(s.trial.core("query", GO, "--snapshot", proof["snapshot"], rc=2)["status"] == "STALE", GO)
    case("restore", scan())
    case("zero", scan(width="0"), "PANIC", reason="ZERO_WINDOW")
    case("construct-only", SAFE + "pub fn run(x:&[u8]){let _=x.windows(0);}", "PANIC", reason="ZERO_WINDOW")
    case("one", scan("w[0] == 7", "1"))
    case("signed", scan("w[0] < 0 && w[1] > 0", ty="[i32]"))
    case("bytes", scan(r'w == b"\r\n"'))
    case("literal-mismatch", scan('w == b"x" && w[2] == 0'))
    case("correlated", scan('w == b"ab" && w[0] != 97 && w[2] == 0'))
    case("short-circuit", scan("w.len() == 2 || w[2] == 0"))
    case("short-circuit-miss", scan("w.len() != 2 || w[2] == 0"), "PANIC")
    case("unreachable-panic", scan("false && panic!()"))
    case("panic", scan('if w[1] == 5 { panic!("stop") } else { false }'), "PANIC",
         reason="EXPLICIT_PANIC")
    case("heap", scan("{let _=Box::new(w[0]);true}"), "ALLOC", trace=("windows(2)", "Box::new"))
    case("named-heap", scan("{let _ptr=Box::new(1u8);true}"), "ALLOC")
    case("omitted-heap", scan("true || {let _=Box::new(0u8);false}"))
    case("scalar", scan("w[1] == want", params=",want:u8"))
    case("bounded", scan("i < w.len() && w[i] > 0", params=",i:usize"))
    case("unbounded", scan("i <= w.len() && w[i] > 0", params=",i:usize"), "PANIC")
    case("short-input", scan("panic!()", prefix="if x.len() >= 2 {return false}"))
    case("can-invoke", scan("panic!()", prefix="if x.len() > 2 {return false}"), "PANIC")
    case("any-false-on-empty", SAFE + """pub fn run(x:&[u8]){
        if x.windows(3).any(|_|true) {let _=x[2];} else if x.len() >= 3 {panic!()}
    }""")
    case("const", "const K:usize=2;"+scan(width="K"))
    case("const-changed", "const K:usize=1;"+scan(width="K"), "PANIC", reason="OUT_OF_BOUNDS")
    case("const-zero", "const K:usize=0;"+scan(width="K"), "PANIC", reason="ZERO_WINDOW")
    case("const-repaired", "const K:usize=2;"+scan(width="K"))
    case("dynamic", scan(width="n", params=",n:usize"), "UNKNOWN", reason="WINDOW_WIDTH", fresh=True)
    case("local-width", scan(width="n", prefix="let n=2;"), "UNKNOWN", reason="WINDOW_WIDTH")
    case("state", scan("{hit=true;hit}", prefix="let mut hit=false;"), "UNKNOWN", reason="WINDOW_PREDICATE")
    case("skipped-state", scan("{hit+=1;false}", prefix="let mut hit=0;if x.len()>=2{return false}"), "UNKNOWN")
    case("move", scan().replace("any(|", "any(move |"), "UNKNOWN")
    case("capture-call", "fn change()->bool{true}"+scan("change()"), "UNKNOWN")
    case("array", scan(ty="[u8;4]"), "UNKNOWN", reason="ITERATOR_RECEIVER")
    case("mutable", scan().replace("x:&[", "x:&mut ["), "UNKNOWN")
    case("dynamic-source", scan().replace("x.windows", "x[1..].windows"), "UNKNOWN")
    case("chunks", scan().replace("windows", "chunks"), "UNKNOWN", reason="ITERATOR_CHAIN")
    case("filter", scan().replace(".any(", ".filter(|_|true).any("), "UNKNOWN")
    case("cross-module", "mod inner{"+scan()+"}"+SAFE+"pub fn run(x:&[u8])->bool{inner::run(x)}")
    case("cross-module-changed", "mod inner{"+scan("w[2]==0")+"}"+SAFE+
         "pub fn run(x:&[u8])->bool{inner::run(x)}", "PANIC", trace=(GO, "meter::inner::run"))


def reduce_expr(op="a.checked_add(n)", ty="i64", seed=None, item="&n"):
    return f"x.iter().try_fold({seed or '0'+ty},|a,{item}| {op})"


def fold(op="a.checked_add(n)", ty="i64", prefix="", **kwargs):
    return SAFE + f"pub fn run(x:&[{ty}])->Option<{ty}>{{{prefix}" + reduce_expr(op, ty, **kwargs) + "}"


def reductions(s):
    case = s.case
    for version in ("v0.1", "v0.2"):
        case("legacy-fold", fold(), "UNKNOWN", rules=version, reason="UNSUPPORTED_SLICE")
        case("legacy-byte-fold", fold(ty="u8"), "UNKNOWN", rules=version)
    proof, _ = case("add", fold(), fresh=True)
    query = s.trial.core("query", GO, "--snapshot", proof["snapshot"])["result"]
    require({x["exit"] for x in query["exits"]} == {"Some", "None"}, query)
    _, stats = case("warm-add", fold())
    require(GO in stats["reused"], stats)
    case("plain-add", fold("Some(a+n)"), "PANIC", reason="OVERFLOW",
         trace=("1 <= j < len",), fresh=True)
    case("plain-sub", fold("Some(a-n)"), "PANIC", reason="OVERFLOW")
    case("sub", fold("a.checked_sub(n)"))
    case("by-ref", fold("a.checked_sub(*n)", item="n"))
    case("later-plain", fold("Some(a+*n)", item="n"), "PANIC", reason="OVERFLOW")
    case("empty-only", fold("Some(a-n)", prefix="if !x.is_empty(){return None}"))
    case("single-add", fold("Some(a+n)", prefix="if x.len()>1{return None}"))
    case("single-sub", fold("Some(a-n)", prefix="if x.len()>1{return None}"), "PANIC")
    case("later-sub", fold("Some(a-n)", seed="-1i64"), "PANIC", trace=("1 <= j < len",))
    case("seed", fold(seed="i64::MAX"))
    case("input-seed", fold(seed="start").replace("x:&", "start:i64,x:&"))
    case("restore", fold())
    for ty in ("i8", "i16", "i32", "isize", "u8", "u16", "u32", "u64", "usize"):
        case("checked-"+ty, fold(ty=ty))
        case("plain-"+ty, fold("Some(a+n)", ty), "PANIC", reason="OVERFLOW")
    body = RESOURCE+"pub fn run(mut t:Ticket,x:&[i64])->Option<i64>{"
    case("discharge-before", body+PAY+"let n="+reduce_expr()+"?;Some(n)}")
    case("leak-on-none", body+"let n="+reduce_expr()+"?;"+PAY+"Some(n)}", "MUST_EXIT",
         trace=("try_fold: first overflow", "None", "Open"), fresh=True)
    case("pay-both", body+"let r="+reduce_expr()+";"+PAY+"r}")
    case("none-unreachable", body+"if x.len()>1{"+PAY+"return None}let n="+reduce_expr()+"?;"+PAY+"Some(n)}")
    case("none-first", body+"let n="+reduce_expr("a.checked_sub(n)")+"?;"+PAY+"Some(n)}",
         "MUST_EXIT", trace=("first item", "None"))
    case("unwrap", SAFE+"pub fn run(x:&[i64])->i64{"+reduce_expr()+".unwrap()}", "PANIC", reason="UNWRAP")
    case("combinator", SAFE+"pub fn run(x:&[i64])->Result<i64,u8>{Ok("+reduce_expr()+".ok_or(1)?)}")
    case("map", fold().replace(".iter()", ".iter().map(|n|n)"), "UNKNOWN", reason="ITERATOR_CHAIN")
    case("reverse", fold().replace(".iter()", ".iter().rev()"), "UNKNOWN")
    case("wrap", fold("Some(a.wrapping_add(n))"), "UNKNOWN", reason="FOLD_TRANSITION")
    case("complex", fold("if n==0{None}else{a.checked_add(n)}"), "UNKNOWN")
    case("non-scalar", SAFE+"pub fn run(x:&[i64])->Option<(i64,i64)>{"
         "x.iter().try_fold((0i64,0i64),|(a,b),&n|Some((a,n)))}", "UNKNOWN")
    case("capture", fold("{i+=1;a.checked_add(n)}", prefix="let mut i=0;"), "UNKNOWN")
    case("other-type", fold(ty="i128"), "UNKNOWN", reason="UNSUPPORTED_SLICE")
    case("reference-elements", SAFE+"pub fn run(x:&[&i64])->Option<i64>{"
         "x.iter().try_fold(0i64,|a,&&n|a.checked_add(n))}", "UNKNOWN")
    case("cached-restore", fold())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        suite = Suite(Path(folder).resolve())
        windows(suite)
        reductions(suite)
        print("M2c PASS", dict(suite.count), flush=True)
