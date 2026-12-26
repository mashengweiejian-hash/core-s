//! Shared reborrows, independent row bounds, and primitive reductions.
use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(rules: Rules, body: &str, expected: u8, why: &str) {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let source = body.replace('@', "#[core_contracts::contract(no_alloc, no_panic)]");
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "readonly-iter-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let src = dir.join("lib.rs");
    fs::write(&src, &source).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: src.clone(),
        contract_macro: true,
        deps: Default::default(),
        features: Default::default(),
    };
    let mut report = Report::default();
    check(
        &dir,
        vec![unit],
        &BTreeMap::from([(src.clone(), digest(&source))]),
        &Value::Null,
        rules,
        &mut report,
    );
    fs::remove_file(src).unwrap();
    fs::remove_dir(dir).unwrap();
    let (code, doc) = report.finish("readonly-iter");
    assert_eq!(code, expected, "{source}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], why, "{source}\n{doc}");
    }
}

#[test]
fn reductions_check_empty_first_and_unbounded_suffix() {
    let peak = "@ fn run(xs:&[u8])->Option<u8>{xs.iter().map(|&x|x).max()}";
    probe(Rules::V06, peak, 0, "");
    probe(Rules::V05, peak, 2, "UNSUPPORTED_EXPRESSION");
    probe(
        Rules::V06,
        "@ fn run(xs:&mut [u8])->u8{let it=xs.iter().map(|&x|x);it.min().unwrap_or(0)}",
        0,
        "",
    );
    probe(
        Rules::V06,
        "@ fn run(xs:&[u8])->Option<u8>{xs.iter().take(0).map(|&x|x+1).max()}",
        0,
        "",
    );
    probe(
        Rules::V06,
        "@ fn run(xs:&[u8])->Option<u8>{xs.iter().map(|&x|x+1).max()}",
        1,
        "OVERFLOW",
    );
    probe(
        Rules::V06,
        "@ fn run(n:usize)->Option<usize>{(0..n).map(|i|{if i==513{panic!()} i}).max()}",
        2,
        "UNPROVEN_REACHABILITY",
    );
    probe(
        Rules::V06,
        "@ fn run(xs:&[u8])->Option<bool>{xs.iter().map(|&x|x==0).max()}",
        2,
        "ITERATOR_ORDER",
    );
}

#[test]
fn independent_integer_range_and_row_bounds() {
    probe(
        Rules::V06,
        "@ fn run(xs:&[u8])->Option<u8>{(0..xs.len()).map(|i|xs[i]).max()}",
        0,
        "",
    );
    probe(
        Rules::V06,
        "@ fn run(n:u16)->Option<u16>{(0..n).map(|i|i).max()}",
        2,
        "ITERATOR_RANGE",
    );
    probe(
        Rules::V06,
        "@ fn run(n:usize)->Option<usize>{(0..=n).map(|i|i).max()}",
        2,
        "ITERATOR_RANGE",
    );
    let declarations="struct Grid{count:usize,rows:Vec<Vec<u8>>} impl Grid {fn width(&self,i:usize)->usize{self.rows[i].len()} fn peak(&self)->usize{(0..self.count).map(|i|self.width(i)).max().unwrap_or(0)}} @ fn run(grid:&Grid)->usize{grid.peak()}";
    probe(Rules::V06, declarations, 1, "OUT_OF_BOUNDS");
    probe(
        Rules::V06,
        &declarations.replace("0..self.count", "0..self.rows.len()"),
        0,
        "",
    );
}

#[test]
fn shared_reborrow_uses_current_contents_after_writes() {
    let input="fn ordered(xs:&[usize])->bool{xs.windows(2).all(|w|matches!(w,[a,b] if a<b))} @ fn run(xs:&mut [usize]) {if xs.len()==2 {xs[0]=3; xs[1]=4; if !ordered(xs){panic!()} }}";
    probe(Rules::V06, input, 0, "");
    probe(
        Rules::V06,
        &input.replace("xs[1]=4", "xs[1]=2"),
        1,
        "EXPLICIT_PANIC",
    );
    probe(Rules::V06,"fn valid(xs:&[usize])->bool{let mut count=0; for &x in xs {if x>count{return false} count=count.max(x+1);}true} @ fn run(xs:&mut [usize])->bool{valid(xs)}",0,"");
    probe(
        Rules::V06,
        "@ fn run(xs:&mut [u8]){let view:&[u8]=xs;for &x in view {if x==0 {panic!()}}}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        Rules::V06,
        "@ fn run(xs:&mut [u8]) {for x in xs {*x=1}}",
        2,
        "ITERATOR_RECEIVER",
    );
}

#[test]
fn window_constants_are_refutable_before_the_guard() {
    // For any two-element input the first write makes the constant pattern
    // fail. Treating ZERO as a binding would incorrectly prove this root.
    let body = "@ fn run(xs:&mut [u8]) {if xs.len()==2 {xs[0]=1; if !xs.windows(2).all(|w|matches!(w,[ZERO,_] if true)){panic!()}}}";
    for decl in [
        "const ZERO:u8=0;",
        "mod m{pub const BYTE:u8=0;} use crate::m::BYTE as ZERO;",
    ] {
        probe(Rules::V06, &format!("{decl}{body}"), 2, "WINDOW_PATTERN");
    }
    probe(
        Rules::V06,
        &format!("const ZERO:u8=0;{}", body.replace("[ZERO,_]", "&[ZERO,_]")),
        2,
        "WINDOW_PATTERN",
    );
    probe(
        Rules::V06,
        &body.replace("[ZERO,_] if true", "[x,_] if *x==1"),
        0,
        "",
    );
}

#[test]
fn move_closure_writes_cannot_change_the_enclosing_copy() {
    for op in ["^=", "<<=", ">>=", "|=", "&=", "*=", "/=", "%="] {
        let body = format!("@ fn run(){{let mut n=1u8; let _=Some(()).map(move |_|{{n{op}1; n}}); if n==1{{panic!()}}}}");
        probe(Rules::V06, &body, 2, "CLOSURE_CAPTURE");
    }
    probe(
        Rules::V06,
        "@ fn run(){let mut n=1u8; let _=Some(()).map(move |_|{vec![{n^=1; n}]; n}); if n==1{panic!()}}",
        2,
        "CLOSURE_CAPTURE",
    );
    probe(
        Rules::V06,
        "@ fn run(){let mut n=1f32; let _=Some(()).map(move |_|{n*=2.0; n}); if n==1.0{panic!()}}",
        2,
        "CLOSURE_CAPTURE",
    );
    probe(
        Rules::V06,
        "@ fn run(xs:&[u8]){let mut n=1u8; let _=xs.iter().map(move |_|{n^=1; n}).max(); if n==1{panic!()}}",
        2,
        "ITERATOR_CAPTURE",
    );
}
