//! Const functions are analyzed as runtime calls, including error exits.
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
        "const-bits-{}-{}",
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
    let (code, doc) = report.finish("const-bits");
    assert_eq!(code, expected, "{source}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], why, "{source}\n{doc}");
    }
}

#[test]
fn const_calls_keep_runtime_effects_and_opt_in() {
    let fold = "@ const fn run(mut x:u64)->u64{let mut d=1;while d<64{x^=x>>d;d<<=1;}x}";
    probe(Rules::V06, fold, 0, "");
    probe(Rules::V05, fold, 2, "UNSUPPORTED_SIGNATURE");
    probe(Rules::V06, "@ const fn run(x:u8)->u8{x+1}", 1, "OVERFLOW");
    probe(
        Rules::V06,
        "const fn inner(x:u8){if x==3{panic!()}} @ fn run(x:u8){inner(x)}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        Rules::V06,
        "@ const fn run<T>(x:T)->T{x}",
        2,
        "UNSUPPORTED_SIGNATURE",
    );
}

#[test]
fn shift_width_comes_only_from_the_left_operand() {
    probe(
        Rules::V06,
        "@ const fn run(x:i16,n:u32)->i16{if n>=i16::BITS {return 0} x>>n}",
        0,
        "",
    );
    probe(
        Rules::V06,
        "@ const fn run(x:u8,n:u32)->u8{x>>n}",
        1,
        "SHIFT_OUT_OF_RANGE",
    );
    probe(
        Rules::V06,
        "@ fn run(x:i32,n:i8)->i32{if n>=32{return 0} x<<n}",
        1,
        "SHIFT_OUT_OF_RANGE",
    );
    probe(
        Rules::V06,
        "@ fn run(x:u8,n:u8)->u8{x>>(n|1u8)}",
        2,
        "SHIFT_RANGE",
    );
    probe(
        Rules::V06,
        "@ fn run(x:u8)->u8{x<<1}",
        2,
        "UNMODELED_ARITHMETIC",
    );
    probe(Rules::V06, "@ fn run(x:u8)->u8{(!x&15)<<4}", 0, "");
    probe(
        Rules::V05,
        "@ fn run(x:u8)->u8{x>>1}",
        2,
        "UNMODELED_ARITHMETIC",
    );
}

#[test]
fn updates_overwrite_prior_facts_and_do_not_assume_truncation_is_lossless() {
    probe(
        Rules::V06,
        "@ fn run(mut x:u8){if x==5{x^=7;x|=4;x&=3;if x==2{panic!()}}}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        Rules::V06,
        "@ fn run(mut x:i8){if x== -3{x>>=1; if x!= -2{panic!()}}}",
        0,
        "",
    );
    probe(
        Rules::V06,
        "@ fn run(mut x:u8){if x==128{x<<=1; if x==0{panic!()}}}",
        2,
        "UNMODELED_ARITHMETIC",
    );
    probe(
        Rules::V06,
        "@ fn run(){let mut n=0u8;while n<12{n+=1;if n==12{panic!()}}}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        Rules::V06,
        "@ const fn run(){let mut n=0u8;while n<20{n+=1;}if n==20{panic!()}}",
        2,
        "LOOP_CARRIED_STATE",
    );
}

#[test]
fn overflowing_literal_is_not_a_mathematical_bound() {
    for case in [
        "#![allow(overflowing_literals)] const K:u8=256; @ const fn run() { if K==0 {panic!()} }",
        "#![allow(overflowing_literals)] @ const fn run(n:u8) { if n==256 {panic!()} }",
        "#![allow(overflowing_literals)] @ const fn run() { if 256u8==0 {panic!()} }",
    ] {
        probe(Rules::V06, case, 2, "INTEGER_WIDTH");
    }
}
