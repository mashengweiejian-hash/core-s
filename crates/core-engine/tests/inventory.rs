use core_engine::{check_with_operations, Advice, Report, Rules, Unit};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

const ENTRY: &str = "#[core_contracts::contract(no_panic)] pub fn run(x:u8)->u8 {x}";

fn evaluate(text: &str, version: Rules) -> (u8, Value, Value) {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "inventory-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let src = dir.join("lib.rs");
    fs::write(&src, text).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: src.clone(),
        contract_macro: true,
        features: Default::default(),
        deps: Default::default(),
    };
    let files = BTreeMap::from([(src, core_engine::digest(text.as_bytes()))]);
    let mut r = Report::default();
    let advice = Some(Advice::Inventory(json!({})));
    let db = check_with_operations(
        &dir,
        vec![unit],
        &files,
        &Value::Null,
        version,
        advice,
        &mut r,
    )
    .database;
    fs::remove_file(dir.join("lib.rs")).unwrap();
    fs::remove_dir(dir).unwrap();
    let (exit, doc) = r.finish("inventory");
    (exit, doc, db)
}

#[test]
fn local_aliases_are_closed_in_their_defining_scope() {
    let src = "mod packet { type Word=u8; pub type Buf=[Word;4]; } use crate::packet::Buf as Data; #[core_contracts::contract(no_panic)] pub fn last(d:&Data)->u8{d[3]}";
    let (rc, d, _) = evaluate(src, Rules::V08);
    assert_eq!(rc, 0, "{d}");
    assert_eq!(evaluate(&src.replace(";4]", ";3]"), Rules::V08).0, 1);
    for def in [
        "type A=B; type B=A;",
        "type A=foreign::Word;",
        "type A<T>=T;",
    ] {
        let (rc, d, _) = evaluate(
            &format!("{def} #[core_contracts::contract(no_panic)] pub fn use_it(a:A){{}}"),
            Rules::V08,
        );
        assert_eq!(rc, 2, "{d}");
        assert_eq!(d["diagnostics"][0]["reason"], "UNMODELED_TYPE_ALIAS");
    }
}
#[test]
fn file_attribute_decisions_are_frozen() {
    for attr in [
        "#![doc(html_no_source)]",
        "#![deny(unused, reason=\"lint\")]",
        "#![warn(clippy::all)]",
        "#![forbid(unsafe_code)]",
        "#![no_std]",
    ] {
        let src = format!("{attr}\n{ENTRY}");
        assert_eq!(evaluate(&src, Rules::V08).0, 0, "{attr}");
    }
}

#[test]
fn extensions_and_unresolved_declarations_cannot_disappear() {
    for declaration in [
        "#![no_implicit_prelude]",
        "#![cfg(target_os=\"none\")]",
        "#![unknown]",
        "#![cfg_attr(test,no_std)]",
        "#![doc=include_str!(\"more.md\")]",
        "#![doc(cfg(unix))]",
        "#![allow(macro!(x))]",
        "#![no_std(unix)]",
        "#[generate] struct X;",
        "#[derive(Custom)] struct X;",
        "struct X{ #[inject] a:u8 }",
        "struct X; impl X{ #[core_contracts::contract(no_alloc)] fn hidden(){} }",
        "fn outer(){ #[core_contracts::contract(no_alloc)] fn hidden(){} }",
        "fn outer(){println!(\"{}\",expand!());}",
        "mod x { #![no_std] }",
        "use other::*;",
        "struct Box;",
        "mod core{}",
        "mod std{}",
        "mod x{ #![unknown] }",
    ] {
        let (rc, d, db) = evaluate(&format!("{declaration}\n{ENTRY}"), Rules::V08);
        assert_eq!(rc, 2, "{declaration} {d}");
        assert!(db.is_null(), "{declaration} {d}");
    }
}

#[test]
fn core_only_resolution_is_scoped_and_explicit() {
    for expr in ["std::mem::drop(x)", "::std::mem::drop(x)", "Box::new(x)"] {
        let (rc, d, _) = evaluate(
            &format!(
                "#![no_std]\n#[core_contracts::contract(no_panic)] pub fn run(x:u8){{{expr};}}"
            ),
            Rules::V08,
        );
        assert_eq!(rc, 2);
        assert_eq!(d["diagnostics"][0]["reason"], "NO_STD_PATH", "{expr} {d}");
    }
    for import in ["use std::mem::drop as discard;", "use ::std::boxed::Box;"] {
        assert_eq!(
            evaluate(&format!("#![no_std]\n{import} {ENTRY}"), Rules::V08).0,
            2
        );
    }
    let (rc,d,_)=evaluate("#![no_std]\nuse core::option::Option; #[core_contracts::contract(no_panic)] pub fn pick(x:u8)->Option<u8>{Some(x)}",Rules::V08);
    assert_eq!(rc, 0, "{d}");
}

#[test]
fn reachable_destructor_fails_only_its_own_root() {
    let text = format!(
        r#"
        struct Guard;
        impl Drop for Guard {{fn drop(&mut self){{panic!();}}}}
        fn acquire(){{let _g=Guard;}}
        #[core_contracts::contract(no_panic)] pub fn affected(){{acquire();}}
        #[cfg(test)] fn test_only(){{}}
        {ENTRY}
    "#
    );
    let (rc, d, db) = evaluate(&text, Rules::V08);
    assert_eq!(rc, 1, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "EXPLICIT_PANIC", "{d}");
    assert_eq!(db["symbols"]["sample::run"]["evidence"], "verified", "{db}");
    assert_eq!(db["symbols"]["sample::affected"]["evidence"], "violation");
    let c = &db["inventory"]["coverage"];
    for (k, n) in [
        ("R", 2),
        ("U", 0),
        ("V", 1),
        ("F", 1),
        ("support", 2),
        ("skipped", 0),
        ("N", 4),
    ] {
        assert_eq!(c[k], n, "{c}");
    }
}

#[test]
fn fixed_ranges_are_half_open_and_utf8_checked() {
    for (expr, rc, reason) in [
        (r#"&"aé"[1..3]"#, 0, ""),
        (r#"&"aé"[..2]"#, 1, "UTF8_BOUNDARY"),
        (r#"&"aé"[..4]"#, 1, "OUT_OF_BOUNDS"),
        ("&s[..1]", 2, "UNPROVEN_SLICE_BOUNDS"),
        ("&s[..0]", 0, ""),
        ("&d[..5]", 1, "OUT_OF_BOUNDS"),
        ("&d[1..3]", 0, ""),
        (r#"s.trim().starts_with("ab")"#, 0, ""),
        ("s.to_string()", 2, "TEXT_ITERATOR"),
        ("s.lines().any(|_|panic!())", 2, "UNPROVEN_REACHABILITY"),
        ("s.lines().any(|line|line.is_empty())", 0, ""),
        ("s.lines().any(|line|line.eq_ignore_ascii_case(s))", 0, ""),
    ] {
        let src=format!("#[core_contracts::contract(no_alloc,no_panic)] pub fn run(s:&str,d:&[u8;4]){{let _={expr};}}");
        let (got, d, _) = evaluate(&src, Rules::V08);
        assert_eq!(got, rc, "{expr}: {d}");
        if rc != 0 {
            assert_eq!(d["diagnostics"][0]["reason"], reason, "{expr}: {d}")
        }
    }
}
#[test]
fn byte_copies_require_the_new_rule_for_fixed_locals() {
    for (bounds, rc) in [("1..3", 0), ("1..4", 1), ("3..5", 1), ("3..2", 1)] {
        let src = format!("#[core_contracts::contract(no_panic)] pub fn read(){{let mut a=[0u8;2]; let d=[5u8;4]; a.copy_from_slice(&d[{bounds}]);}}");
        let (old, report, _) = evaluate(&src, Rules::V08);
        assert_eq!(old, 2, "{report}");
        assert_eq!(report["diagnostics"][0]["reason"], "FIXED_METHOD");
        let (got, d, _) = evaluate(&src, Rules::V10);
        assert_eq!(got, rc, "{bounds}: {d}");
        if rc != 0 {
            assert_eq!(d["diagnostics"][0]["code"], "PANIC", "{d}");
        }
    }
}

#[test]
fn inherent_methods_require_an_exact_plain_receiver() {
    let base="struct Cell { level:u8 } impl Cell {fn make(x:u8)->Self{Self{level:x}} fn level(&self)->u8 { self.level }} #[core_contracts::contract(no_panic)] pub fn run(x:u8)->u8{let c=Cell::make(x); c.level()}";
    let (rc, d, _) = evaluate(base, Rules::V08);
    assert_eq!(rc, 0, "{d}");
    let (rc, d, _) = evaluate(
        &base.replace("self.level }", "self.level + 1 }"),
        Rules::V08,
    );
    assert_eq!(rc, 1, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "OVERFLOW");
    let owned = "struct Other{state:u8} impl Drop for Other {fn drop(&mut self){panic!();}}";
    let (rc, d, _) = evaluate(
        &format!("{owned} #[core_contracts::contract(no_panic)] pub fn run(_obj:Other){{}}"),
        Rules::V08,
    );
    assert_eq!(rc, 1, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "EXPLICIT_PANIC");
}

#[test]
fn incomplete_facts_never_certify_or_prove_a_dependent_violation() {
    let contract = "#[core_contracts::contract(no_panic,no_alloc)] pub fn run(mut x:u8)";
    for (body, code, reason) in [
        (
            "if x==4 {x=x.reverse_bits(); if x==4 {panic!();}}",
            2,
            "DEPENDENT_UNKNOWN",
        ),
        (
            "x=x.reverse_bits(); let _=vec![1];",
            1,
            "UNMODELED_PURE_VALUE",
        ),
        ("let _ = x.reverse_bits();", 2, "UNMODELED_PURE_VALUE"),
    ] {
        let (rc, d, db) = evaluate(&format!("{contract}{{{body}}}"), Rules::V08);
        assert_eq!(rc, code, "{body}: {d}");
        assert!(
            d["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|v| v["reason"] == reason && v["evidence"] == "incomplete"),
            "{d}"
        );
        assert_ne!(db["symbols"]["sample::run"]["evidence"], "verified");
    }
}

#[test]
fn vector_evaluation_visits_elements_before_count_even_for_zero() {
    for (items, code) in [
        ("{panic!(); 2u8}; {let _=Box::new(1); 0}", "PANIC"),
        ("{let _=Box::new(1); 2u8}; {panic!(); 0}", "ALLOC"),
        ("1u8, {panic!(); 2u8}", "PANIC"),
        ("1u8; {panic!(); 0}", "PANIC"),
    ] {
        let src = format!(
            "#[core_contracts::contract(no_panic,no_alloc)] pub fn run(){{ let _=vec![{items}]; }}"
        );
        let (rc, d, _) = evaluate(&src, Rules::V08);
        assert_eq!(rc, 1, "{d}");
        assert_eq!(d["diagnostics"][0]["code"], code, "{d}");
    }
}

#[test]
fn primitive_text_and_plain_error_enums_have_distinct_bindings() {
    let entry="#[core_contracts::contract(no_panic)] pub fn run(s:&str)->Result<(),E>{if s.is_empty(){return Err(E::Empty);}Ok(())}";
    let ty = "#[derive(Clone,Copy)] #[repr(u8)] pub enum E{Empty=1}";
    let (rc, d, _) = evaluate(&format!("use std::str; {ty} {entry}"), Rules::V08);
    assert_eq!(rc, 0, "{d}");
    for shadow in ["struct str;", "use foreign::Word as str;"] {
        assert_eq!(evaluate(&format!("{shadow} {ty} {entry}"), Rules::V08).0, 2);
    }
}

#[test]
fn block_items_stop_the_owner_without_poisoning_other_roots() {
    for body in [
        "let n = f(x); use crate::helper as f; n",
        "use crate::{helper as f}; f(x)",
        "const OFFSET:u8=0; x + OFFSET",
        "type Byte=u8; let y:Byte=x; y",
        "struct Local(u8); Local(x).0",
        "enum Local { First } let _ = Local::First; x",
        "fn local(y:u8)->u8 {y} local(x)",
        "if x==0 {use crate::helper as f; f(x)} else {x}",
    ] {
        let src = format!(
            "{ENTRY} fn helper(x:u8)->u8 {{x}}
            #[core_contracts::contract(no_panic)] pub fn affected(x:u8)->u8 {{{body}}}"
        );
        let (rc, d, db) = evaluate(&src, Rules::V08);
        assert_eq!(rc, 2, "{body}: {d}");
        assert_eq!(d["diagnostics"].as_array().unwrap().len(), 1);
        assert_eq!(d["diagnostics"][0]["reason"], "BLOCK_ITEM", "{body}: {d}");
        assert_eq!(d["diagnostics"][0]["symbol"], "sample::affected", "{d}");
        assert_eq!(db["symbols"]["sample::run"]["evidence"], "verified");
        assert_eq!(db["symbols"]["sample::affected"]["evidence"], "unknown");
        let c = &db["inventory"]["coverage"];
        for (key, n) in [("R", 2), ("V", 1), ("U", 1), ("F", 0)] {
            assert_eq!(c[key], n, "{c}");
        }
    }
}

#[test]
fn local_import_cannot_be_followed_through_a_helper() {
    let src = format!(
        "{ENTRY} fn opaque(x:u8)->u8 {{ let v=f(x); use crate::run as f; v }}
        #[core_contracts::contract(no_panic)] pub fn caller(x:u8)->u8 {{opaque(x)}}"
    );
    let (rc, d, db) = evaluate(&src, Rules::V08);
    assert_eq!(rc, 2, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "BLOCK_ITEM", "{d}");
    assert_eq!(db["symbols"]["sample::run"]["evidence"], "verified");
    assert_eq!(db["symbols"]["sample::caller"]["evidence"], "unknown");
}

#[test]
fn constant_cfg_on_an_item_free_block_only_stops_the_owner() {
    for predicate in ["any()", "all()"] {
        let src = format!(
            "{ENTRY} #[core_contracts::contract(no_panic)] pub fn affected() {{
                #[cfg({predicate})] {{ let _ = 1u8; }}
            }}"
        );
        let (rc, d, db) = evaluate(&src, Rules::V08);
        assert_eq!(rc, 2, "{d}");
        assert_eq!(d["diagnostics"].as_array().unwrap().len(), 1);
        assert_eq!(d["diagnostics"][0]["reason"], "BODY_ATTRIBUTE", "{d}");
        assert_eq!(d["diagnostics"][0]["symbol"], "sample::affected");
        assert_eq!(db["symbols"]["sample::run"]["evidence"], "verified");
        assert_eq!(db["symbols"]["sample::affected"]["evidence"], "unknown");
    }
}

#[test]
fn opaque_block_items_still_block_the_entire_inventory() {
    for body in [
        "#[unknown] use crate::run as f;",
        "#[cfg(any())] use crate::run as f;",
        "#[cfg(unknown)] { let _ = 1; }",
        "#[cfg_attr(all(), unknown)] {}",
        "#[cfg(any())] { use crate::run as f; }",
        "#[cfg(all())] { opaque!(); }",
        "#[cfg(any())] #[unknown] {}",
        "use crate::run as f; expand!();",
        "use crate::other as panic; panic!();",
        "const X:u8={ opaque!() };",
        "type Byte=opaque!();",
        "struct X { #[unknown] x:u8 }",
        "struct X; impl Drop for X {fn drop(&mut self){}}",
        "mod hidden {pub fn f(){}}",
        "macro_rules! hidden {() => {}}",
        "#[core_contracts::contract(no_alloc)] fn hidden(){}",
    ] {
        let src =
            format!("{ENTRY} #[core_contracts::contract(no_alloc)] pub fn affected(){{{body}}}");
        let (rc, d, db) = evaluate(&src, Rules::V08);
        assert_eq!(rc, 2, "{body}: {d}");
        assert_eq!(
            d["diagnostics"][0]["reason"], "INCOMPLETE_INVENTORY",
            "{body}: {d}"
        );
        assert_eq!(d["coverage"]["checked"], 0);
        assert!(db.is_null(), "{db}");
    }
}

#[test]
fn tuple_variant_has_no_callee_but_its_arguments_do() {
    let input = "
        enum Issue { Range(f32) }
        fn adjust(x: f32) -> f32 { x.abs() }
        #[core_contracts::contract(no_panic)]
        pub fn run(x: f32) -> Result<f32, Issue> {
            if x < 0.0 { Err(Issue::Range(adjust(x))) } else { Ok(x) }
        }";
    let (code, doc, db) = evaluate(input, Rules::V08);
    assert_eq!(code, 0, "{doc}");
    let root = &db["symbols"]["sample::run"];
    assert_eq!(root["opaque"], false);
    assert_eq!(root["calls"], json!(["sample::adjust"]));
    assert_eq!(root["evidence"], "verified");

    // A local constructor name is insufficient when the payload is opaque.
    let changed = input
        .replace("Range(f32)", "Range(std::io::Error)")
        .replace("adjust(x)", "std::io::Error::other(\"e\")");
    let (code, _, db) = evaluate(&changed, Rules::V08);
    assert_eq!(code, 2);
    assert_eq!(db["symbols"]["sample::run"]["opaque"], true);
    let nested = input.replace("adjust(x)", "std::convert::identity(x)");
    assert_eq!(
        evaluate(&nested, Rules::V08).2["symbols"]["sample::run"]["opaque"],
        true
    );
}

fn view_case(body: &str, rules: Rules, exit: u8, reason: &str) {
    let src = format!("#![no_std]\n#[core_contracts::contract(no_panic)] pub fn run{body}");
    let (got, report, _) = evaluate(&src, rules);
    assert_eq!(got, exit, "{body}: {report}");
    if exit != 0 {
        let d = &report["diagnostics"][0];
        assert_eq!(
            d["code"],
            if exit == 1 { "PANIC" } else { "UNKNOWN" },
            "{report}"
        );
        assert_eq!(d["reason"], reason, "{body}: {report}");
    }
}

#[test]
fn shared_fixed_views_keep_exact_cells_and_lengths() {
    for case in [
        "(n:usize) {let a=[2u8,3,4]; if n<=3 {let s=&a[n..]; if s.len()!=3-n {panic!()}}}",
        "() {let a=[7u16,8,9]; let s=&a[1..]; if s[0]!=8 || !s[2..].is_empty(){panic!()}}",
        "() {let a=[1u8,2,3]; take(&a[1..]);} fn take(s:&[u8]){if s.len()!=2 || s[1]!=3 {panic!()}}",
        "() {take(&[4,5]);} fn take(s:&[u16]) {next(s);} fn next(s:&[u16]) {let _=s[1]+1;}",
        "(d:&mut [u8]) {if d.len()==2 {let a=[4u8,5]; d.copy_from_slice(&a); if d[1]!=5 {panic!()}}}",
        "(d:&mut [u8]) {if d.len()>=3 {d[0]=9; let a=[0u8,4,5]; d[1..3].copy_from_slice(&a[1..]); if d[0]!=9 || d[1]!=4 || d[2]!=5 {panic!()}}}",
        "(s:&[u8]) {if s.len()>=3 {let mut a=[0u8;2]; a.copy_from_slice(&s[1..3]); if a[1]!=s[2] {panic!()}}}",
    ] {
        view_case(case, Rules::V10, 0, "");
    }
}

#[test]
fn fixed_view_faults_survive_copies_and_calls() {
    for (case, reason) in [
        ("() {let a=[0u8;3]; let _=&a[1..4];}", "OUT_OF_BOUNDS"),
        ("() {let a=[0u8;3]; let _=&a[2..1];}", "OUT_OF_BOUNDS"),
        (
            "(d:&mut [u8]) {if d.len()==2 {let a=[0u8;3]; d.copy_from_slice(&a[2..4]);}}",
            "OUT_OF_BOUNDS",
        ),
        (
            "(d:&mut [u8]) {if d.len()==2 {let a=[0u8;3]; d.copy_from_slice(&a);}}",
            "LENGTH_MISMATCH",
        ),
        ("(n:usize){let a=[0u8;3]; let _=&a[n..n+2];}", "OVERFLOW"),
        (
            "(n:usize,s:&[u8]) {let mut a=[0u8;2]; a.copy_from_slice(&s[n..n+2]);}",
            "OVERFLOW",
        ),
        (
            "(d:&mut [u8]) {if d.len()==1 {d.copy_from_slice(&[255u8]); let _=d[0]+1;}}",
            "OVERFLOW",
        ),
        (
            "(x:u8) {let a=[0u8,x]; take(&a[1..]);} fn take(s:&[u8]) {let _=s[0]+1;}",
            "OVERFLOW",
        ),
        (
            "() {let a=[1u8,2]; take(&a[..1]);} fn take(s:&[u8]) {let _=s[1];}",
            "OUT_OF_BOUNDS",
        ),
    ] {
        view_case(case, Rules::V10, 1, reason);
    }
}

#[test]
fn fixed_borrow_is_closed_only_for_local_scalar_copies() {
    view_case(
        "() {let a=[[2u8;2];2]; let _=&a[..];}",
        Rules::V10,
        2,
        "SLICE_RECEIVER",
    );
    view_case(
        "(a:&[u8;3])->&[u8] {&a[..2]}",
        Rules::V10,
        2,
        "BORROW_ESCAPE",
    );
    for (case, reason) in [
        ("() {let a=[0u8;3]; let _=&a[1..];}", "SLICE_RECEIVER"),
        (
            "(d:&mut [u8]) {let a=[7u8;3]; d.copy_from_slice(&a[..2]);}",
            "SLICE_RECEIVER",
        ),
        (
            "() {let mut a=[0u8;2]; a.copy_from_slice(&[1u8,2]);}",
            "FIXED_METHOD",
        ),
    ] {
        view_case(case, Rules::V08, 2, reason);
    }
}

#[test]
fn fixed_store_preserves_width_siblings_and_evaluation_order() {
    for case in [
        "() {let mut a=[3u16,5,7]; a[1]=9; if a[0]!=3 || a[1]!=9 || a[2]!=7 {panic!()}}",
        "() {let mut a=[false,true]; a[0]=true; if !a[0] || !a[1] {panic!()}}",
        "() {let mut a=[0u8;3]; a[..2].copy_from_slice(&[4u8,5]); a[2]=a[1]; if a[0]!=4 || a[1]!=5 || a[2]!=5 {panic!()}}",
        "() {let mut a=[0u8;2]; let mut i=1usize; a[{i+=1; i}]={i-=1; 7}; if i!=1 || a[1]!=7 {panic!()}}",
    ] {
        view_case(case, Rules::V10, 0, "");
    }
}

#[test]
fn symbolic_fixed_store_binds_the_slot_and_invalidates_old_facts() {
    for case in [
        "(i:usize) {if i<3 {let mut a=[0u8;3]; a[i]=9; if a[i]!=9 || (i!=0 && a[0]!=0) {panic!()}}}",
        "(i:usize) {if i<128 {let mut a=[7u8;128]; a[i]=4; if a[i]!=4 {panic!()}}}",
    ] {
        view_case(case, Rules::V10, 0, "");
    }
    // Only one of the legal indices reaches the overflow.
    view_case(
        "(i:usize) {if i<3 {let mut a=[0u8;3]; a[i]=255; let _=a[2]+1;}}",
        Rules::V10,
        1,
        "OVERFLOW",
    );
}

#[test]
fn fixed_store_rejects_reachable_faults_and_keeps_legacy_refusal() {
    for case in [
        "() {let mut a=[0u8;2]; a[2]=7;}",
        "() {let mut a=[0u8;0]; a[0]=7;}",
        "(i:usize) {if i<=3 {let mut a=[0u8;3]; a[i]=1;}}",
        "(i:usize) {let mut a=[0u8;2]; a[i]=1;}",
    ] {
        view_case(case, Rules::V10, 1, "OUT_OF_BOUNDS");
        view_case(case, Rules::V08, 2, "ARRAY_WRITE");
    }
    for case in [
        "() {let mut a=[0u8;2]; a[0]=255; let _=a[0]+1;}",
        "() {let mut a:[u8;2]=[0;2]; a[1]=255; let _=a[1]+1;}",
        "(x:u8) {let mut a=[0u8;2]; a[1]=x; let _=a[1]+1;}",
    ] {
        view_case(case, Rules::V10, 1, "OVERFLOW");
        view_case(case, Rules::V08, 2, "ARRAY_WRITE");
    }
    for case in [
        "() {let mut a=[[0u8;2];2]; a[0]=[1u8;2];}",
        "() {let mut a=[[0u8;2];2]; a[0][0]=1;}",
    ] {
        view_case(case, Rules::V10, 2, "ARRAY_WRITE");
    }
    view_case(
        "() {let mut a=[0u8;2]; a[1]=4;}",
        Rules::V08,
        2,
        "ARRAY_WRITE",
    );
}

#[test]
fn inferred_cells_share_a_checked_width_without_losing_sibling_values() {
    for case in [
        "(x:u8){let mut a=[0;3]; a[1]=x; if a[0]!=0 || a[1]!=x || a[2]!=0 {panic!()}}",
        "(x:i16){let mut a=[0;N]; a[2]=x; if a[2]!=x || a[0]!=0 {panic!()}} const N:usize=3;",
        "(x:u16){let mut a=[1,2,3]; a[0]=4; a[1]=x; if a[0]!=4 || a[2]!=3 {panic!()}}",
        "(i:usize,x:u32){if i<3 {let mut a=[0;3]; a[i]=x; if a[i]!=x || (i!=2 && a[2]!=0){panic!()}}}",
        "(){let mut a=[0;3]; a[1]=3; if a[1]!=3 || a[0]!=0 {panic!()}}",
        "(){let mut a=[false;2]; a[0]=true; if !a[0] || a[1] {panic!()}}",
    ] {
        view_case(case,Rules::V10,0,"");
    }
    for case in [
        "(x:u8){let mut a=[0;2]; a[0]=x; let _=a[0]+1;}",
        "(i:usize){if i<2 {let mut a=[0;2]; a[i]=255u8; let _=a[1]+1;}}",
        "(){let mut a=[0;2]; a[1]=1u8; a[0]=255; let _=a[0]+1;}",
    ] {
        view_case(case, Rules::V10, 1, "OVERFLOW");
        view_case(case, Rules::V08, 2, "ARRAY_WRITE");
    }
    // Lint settings can allow truncating literals. A width witness must
    // also validate the original cells, not just the newly written one.
    view_case(
        "(x:u8){let mut a=[256;2]; a[0]=x;}",
        Rules::V10,
        2,
        "ARRAY_WRITE",
    );
    view_case(
        "(){let mut a=[0;2]; a[0]=3; let _=a[0]+2;}",
        Rules::V10,
        2,
        "UNTYPED_ARITHMETIC",
    );
}

#[test]
fn fixed_places_update_one_owner_including_direct_mutable_loans() {
    for case in [
        "(x:u8){let mut a=[0;3]; let b=&mut a; b[1]=x; if b[1]!=x || a[2]!=0 || a[1]!=x {panic!()}}",
        "(x:u8){let mut a=[0;3]; (&mut a)[1]=x; if a[1]!=x {panic!()}}",
        "(x:u8){let mut a=[0;3]; let b:&mut [u8;3]=&mut a; (*b)[1]=x; if a[1]!=x {panic!()}}",
        "(a:&mut [u8;3],x:u8){a[1]=x; if a[1]!=x {panic!()}}",
        "(a:&mut A,x:u8){a.b[1]=x; if a.b[1]!=x {panic!()}} pub struct A {b:[u8;3]}",
        "(mut a:A,x:u8){a.b[1]=x; if a.b[1]!=x {panic!()}} pub struct A {b:[u8;3]}",
        "(x:u8){let mut a=A{b:[0;3]}; let saved=a.b; a.b[1]=x; if saved[1]!=0 || a.b[1]!=x {panic!()}} struct A {b:[u8;3]}",
        "(x:u8){let mut a=[0;3]; put(&mut a,x); if a[1]!=x {panic!()}} fn put(v:&mut [u8;3],x:u8){v[1]=x;}",
        "(){let mut a=[2u8;2]; let mut b=a; let p=&mut b; p[0]=3; if a[0]!=2 || b[0]!=3 {panic!()}}",
    ] {
        view_case(case,Rules::V10,0,"");
    }
    for case in [
        "(x:u8){let mut a=[0;2]; let p=&mut a; p[0]=x; let _=a[0]+1;}",
        "(){let mut s=A{data:[0;3]}; let p=&mut s.data; p[2]=255; let _=s.data[2]+1;} struct A {data:[u8;3]}",
        "(x:u8){let mut a=[0;2]; put(&mut a,x); let _=a[0]+1;} fn put(v:&mut [u8;2],x:u8){v[0]=x;}",
    ] {
        view_case(case,Rules::V10,1,"OVERFLOW");
    }
}

#[test]
fn fixed_places_keep_reachable_bounds_and_reject_unresolved_aliases() {
    for case in [
        "(x:u8){let mut a=[0;2]; a[2]=x;}",
        "(i:usize,x:u8){if i<=2 {let mut a=[0;2]; a[i]=x;}}",
    ] {
        view_case(case, Rules::V10, 1, "OUT_OF_BOUNDS");
        view_case(case, Rules::V08, 2, "ARRAY_WRITE");
    }
    for case in [
        "(i:usize){let mut a=[0;2]; let p=&mut a; if i<=2 {p[i]=1u8;}}",
        "(i:usize){let mut s=A{b:[0;2]}; if i<=2 {s.b[i]=2;}} struct A {b:[u8;2]}",
        "(a:&mut [u8;2],i:usize){if i<=2 {a[i]=1;}}",
    ] {
        view_case(case, Rules::V10, 1, "OUT_OF_BOUNDS");
    }
    view_case("(pick:bool){let mut a=[1u8;2]; let mut b=[2u8;2]; let p=if pick {&mut a} else {&mut b}; p[0]=0;}",Rules::V10,2,"COMPLEX_ALIAS");
    view_case(
        "(){let mut a=[[0u8;2];2]; (&mut a)[0]=[1u8;2];}",
        Rules::V10,
        2,
        "ARRAY_WRITE",
    );
    view_case(
        "(x:u8){let mut a=[0;2]; a[1]=x;}",
        Rules::V08,
        2,
        "ARRAY_WRITE",
    );
}
