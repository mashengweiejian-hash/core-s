//! Float effects and witness boundaries are opt-in, under the v0.6 rules.
use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(rules: Rules, text: &str, expected: u8) -> Value {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let source = text.replace('@', "#[core_contracts::contract(no_alloc, no_panic)]");
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "float-effects-{}-{}",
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
    let (code, doc) = report.finish("float-effects");
    assert_eq!(code, expected, "{source}\n{doc}");
    doc["diagnostics"].clone()
}

#[test]
fn exact_primitive_operators_and_option_boundary() {
    let source = r#"
        use core::f32::consts::{PI as TURN,FRAC_PI_2};
        const STEP:f32 = 0.25;
        fn normalize(x:f32)->f32 { -x * TURN % FRAC_PI_2 }
        @ pub fn run(x:f32,n:i32)->f32 {
            let mut f = normalize(x);
            f += 1.0;
            f -= STEP;
            f *= 2.0;
            f /= 0.0;
            f %= -0.0;
            f32::cos(f).powi(n).sin().sqrt().abs().powf(0.5)
        }"#;
    probe(Rules::V06, source, 0);
    probe(Rules::V05, source, 2);
    probe(
        Rules::V06,
        "@ fn run(x:Option<f32>)->f32 { x.unwrap_or(0.0) * 2.0 }",
        0,
    );
}

#[test]
fn nan_is_unordered_infinity_is_ordered_and_zeros_compare_equal() {
    probe(
        Rules::V06,
        r#"
        @ fn run(x:f32) {
            if x < x || x > x || x == f32::NAN {panic!()}
            if x <= f32::NAN || x >= f32::NAN {panic!()}
            if x >= 1.0 && x < 1.0 {panic!()}
            if x > f32::INFINITY || x < f32::NEG_INFINITY {panic!()}
            if x.is_nan() && x == x {panic!()}
            if x == -0.0 && x != 0.0 {panic!()}
        }"#,
        0,
    );
    let d = probe(
        Rules::V06,
        "@ fn run(x:f64) { if !(x < 0.0 || x >= 0.0) {panic!()} }",
        1,
    );
    assert_eq!(d[0]["path"][1], "x=NaN");
    let d = probe(
        Rules::V06,
        "@ fn run(x:f32) { if x > f32::MAX {panic!()} }",
        1,
    );
    assert_eq!(d[0]["reason"], "EXPLICIT_PANIC");
    probe(
        Rules::V06,
        "@ fn run() { if 1.0f64 / -0.0 != f64::NEG_INFINITY { panic!() } }",
        0,
    );
    probe(
        Rules::V06,
        "@ fn run() { if (0.0f32 / 0.0).is_nan() { panic!() } }",
        1,
    );
}

#[test]
fn operand_effects_survive_and_uncertain_paths_are_not_evidence() {
    let d = probe(
        Rules::V06,
        "fn exp()->f64{ panic!() } @ fn run(x:f64)->f64 {x.powf(exp())}",
        1,
    );
    assert_eq!(d[0]["reason"], "EXPLICIT_PANIC");
    let d = probe(
        Rules::V06,
        "@ fn run(x:f32) {if x != x {let _ = Box::new(x);}}",
        1,
    );
    assert_eq!(d[0]["code"], "ALLOC");
    let d = probe(
        Rules::V06,
        "@ fn run(x:f64) {if x.sin() > 2.0 {panic!()}}",
        2,
    );
    assert_eq!(d[0]["reason"], "UNPROVEN_REACHABILITY");
    let d = probe(Rules::V06, "@ fn run(x:f32,y:f32)->f32 {x.clamp(y,1.0)}", 2);
    assert_eq!(d[0]["reason"], "FLOAT_METHOD");
}

#[test]
fn block_constants_have_item_scope_and_are_not_local_bindings_in_patterns() {
    probe(
        Rules::V06,
        "use std::f64::consts::PI; @ fn run()->f64 { const TURN:f64=2.0*PI; TURN }",
        0,
    );
    let shadow=probe(Rules::V06, "use std::f64::consts::PI; @ fn run(){const TURN:f64=2.0*PI; const PI:f64=0.0; if TURN==0. {panic!()}}",2);
    assert_eq!(shadow[0]["reason"], "SHADOWED_CONSTANT");
    probe(
        Rules::V06,
        r#"
        @ fn run(x:f64)->f64 {
            let first=STEP*x;
            const STEP:f64=2.0/3.0;
            let inner={ const STEP:f64=-2.0; STEP };
            if inner > 0.0 || STEP < 0.0 {panic!()}
            first / inner
        }"#,
        0,
    );
    probe(
        Rules::V06,
        "@ fn run(x:Option<f32>) {const K:f32=1.; if let Some(K)=x {return} panic!()}",
        2,
    );
    probe(
        Rules::V06,
        "const fn k()->f32 {1.} @ fn run()->f32 {const X:f32=k(); X}",
        2,
    );
}

#[test]
fn method_names_do_not_identify_std_or_hide_ordinary_calls() {
    let d=probe(Rules::V06,"struct Number; impl Number { fn sin(self)->f64 { panic!() } } @ fn run(x:Number)->f64 {x.sin()}",1);
    assert_eq!(d[0]["reason"], "EXPLICIT_PANIC");
    probe(Rules::V06, "mod std {} @ fn run(x:f64)->f64 { x.sin() }", 2);
    probe(Rules::V06, "struct f32; @ fn run(x:f32) { let _=x; }", 2);
}

#[test]
fn typed_rounding_and_replacement_are_width_sensitive() {
    probe(
        Rules::V06,
        "@ fn run() { let n:f32=16777217.; if n != 16777216. { panic!() } }",
        0,
    );
    probe(
        Rules::V06,
        "@ fn run() { let n:f64=16777217.; if n != 16777216. { panic!() } }",
        1,
    );
    probe(
        Rules::V06,
        "@ fn run(mut x:f64) { if x.is_nan(){return} x=f64::NAN; if x!=x {panic!()} }",
        1,
    );
}

#[test]
fn raw_names_and_macro_patterns_cannot_hide_a_constant_test() {
    for source in [
        "@ fn run(){const K:f32=1.; let _=vec![if let Some(K)=Some(2f32){1u8}else{panic!()};0];}",
        "@ fn run(){let _=vec![{const K:f32=1.; if let Some(K)=Some(2f32){1u8}else{panic!()}};0];}",
        "const K:f32=1.; @ fn run(){let _=vec![if let Some(K)=Some(2f32){1u8}else{panic!()};0];}",
        "@ fn run(x:Option<f32>){const K:f32=1.; match x {Some(K)=>(),_=>panic!()}}",
        "@ fn run(){const r#K:f32=1.; if let Some(K)=Some(2f32) {return} panic!()}",
        "@ fn run(){const K:f32=1.; if let Some(r#K)=Some(2f32) {return} panic!()}",
        "@ fn run(r#x:f32){if x!=x{panic!()}}",
        "@ fn run(x:f32){let _=vec![if r#x!=x {panic!()} else {1u8};0];}",
    ] {
        probe(Rules::V06, source, 2);
    }
}

#[test]
fn no_stale_value_after_a_compound_store() {
    for op in ["*=", "/=", "%="] {
        probe(Rules::V06, &format!("#[derive(Clone,Copy)] struct P(f32); @ fn run(){{let mut p=P(1.0); p.0 {op} 2.0; if p.0==2.0 {{panic!()}}}}"),2);
    }
    probe(
        Rules::V06,
        "@ fn run(mut p:Box<f32>){if *p==1.0{*p*=2.0;if *p==2.0{panic!()}}}",
        2,
    );
}

#[test]
fn fixed_discarded_counter_proves_all_float_transitions() {
    probe(
        Rules::V06,
        "@ fn run(x:f32)->f32 {let mut t=0.0f32;for _ in 0..10u32 {if x<t{break} t+=0.5;} t}",
        0,
    );
    probe(
        Rules::V06,
        "@ fn run(){let mut t=0.0f32;for _ in 0..10u32 {if t>2.0 {panic!()} t+=0.5;}}",
        2,
    );
    probe(
        Rules::V06,
        "@ fn run(){let mut t=0.0f32;for _ in 0..10u32 {if t==0.0 {panic!()} t+=0.5;}}",
        1,
    );
    probe(Rules::V06, "@ fn run(){let mut t=0.0f32;let mut n=0u8; for _ in 0..10u32 {n+=1; t+=0.5; if n==9 {panic!()} }}",2);
    probe(
        Rules::V06,
        "@ fn run(){let mut t=0.0f32;for _ in 0..0u32 {t=1.0; panic!()} if t!=0.0 {panic!()}}",
        0,
    );
}
