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
    let advice = version.supports_v4().then(|| Advice::Inventory(json!({})));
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
    let (rc, d, _) = evaluate(src, Rules::V05);
    assert_eq!(rc, 0, "{d}");
    assert_eq!(evaluate(&src.replace(";4]", ";3]"), Rules::V05).0, 1);
    for def in [
        "type A=B; type B=A;",
        "type A=foreign::Word;",
        "type A<T>=T;",
    ] {
        let (rc, d, _) = evaluate(
            &format!("{def} #[core_contracts::contract(no_panic)] pub fn use_it(a:A){{}}"),
            Rules::V05,
        );
        assert_eq!(rc, 2, "{d}");
        assert_eq!(d["diagnostics"][0]["reason"], "UNMODELED_TYPE_ALIAS");
    }
}
#[test]
fn old_file_attribute_decisions_are_frozen() {
    for attr in [
        "#![doc(html_no_source)]",
        "#![deny(unused, reason=\"lint\")]",
        "#![warn(clippy::all)]",
        "#![forbid(unsafe_code)]",
        "#![no_std]",
    ] {
        let src = format!("{attr}\n{ENTRY}");
        for rules in [Rules::V01, Rules::V02, Rules::V03, Rules::V04] {
            let (rc, d, _) = evaluate(&src, rules);
            assert_eq!(rc, 2);
            assert_eq!(d["diagnostics"][0]["reason"], "FILE_ATTRIBUTE");
        }
        assert_eq!(evaluate(&src, Rules::V05).0, 0, "{attr}");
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
        let (rc, d, db) = evaluate(&format!("{declaration}\n{ENTRY}"), Rules::V05);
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
            Rules::V05,
        );
        assert_eq!(rc, 2);
        assert_eq!(d["diagnostics"][0]["reason"], "NO_STD_PATH", "{expr} {d}");
    }
    for import in ["use std::mem::drop as discard;", "use ::std::boxed::Box;"] {
        assert_eq!(
            evaluate(&format!("#![no_std]\n{import} {ENTRY}"), Rules::V05).0,
            2
        );
    }
    let (rc,d,_)=evaluate("#![no_std]\nuse core::option::Option; #[core_contracts::contract(no_panic)] pub fn pick(x:u8)->Option<u8>{Some(x)}",Rules::V05);
    assert_eq!(rc, 0, "{d}");
}

#[test]
fn only_the_reachable_opaque_receiver_stops_its_root() {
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
    let (rc, d, db) = evaluate(&text, Rules::V05);
    assert_eq!(rc, 2, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "CUSTOM_DROP", "{d}");
    assert_eq!(db["symbols"]["sample::run"]["evidence"], "verified", "{db}");
    assert_eq!(db["symbols"]["sample::affected"]["evidence"], "unknown");
    let c = &db["inventory"]["coverage"];
    for (k, n) in [
        ("R", 2),
        ("U", 1),
        ("V", 1),
        ("support", 1),
        ("skipped", 1),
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
        ("s.lines().any(|_|panic!())", 2, "ITERATOR_PATTERN"),
        ("s.lines().any(|line|line.is_empty())", 2, "TEXT_CLOSURE"),
        ("s.lines().any(|line|line.eq_ignore_ascii_case(s))", 0, ""),
    ] {
        let src=format!("#[core_contracts::contract(no_alloc,no_panic)] pub fn run(s:&str,d:&[u8;4]){{let _={expr};}}");
        let (got, d, _) = evaluate(&src, Rules::V05);
        assert_eq!(got, rc, "{expr}: {d}");
        if rc != 0 {
            assert_eq!(d["diagnostics"][0]["reason"], reason, "{expr}: {d}")
        }
    }
}
#[test]
fn byte_copies_and_dynamic_endpoints() {
    for (bounds, rc, reason) in [
        ("1..3", 0, ""),
        ("1..4", 1, "COPY_LENGTH"),
        ("3..5", 1, "OUT_OF_BOUNDS"),
        ("i..i+2", 1, "OVERFLOW"),
    ] {
        let src=format!("#[core_contracts::contract(no_panic)] pub fn read(d:&[u8;4],i:usize)->u16{{let mut a=[0;2]; a.copy_from_slice(&d[{bounds}]); u16::from_be_bytes(a)}}");
        let (got, d, _) = evaluate(&src, Rules::V05);
        assert_eq!(got, rc, "{bounds}: {d}");
        if rc != 0 {
            assert_eq!(d["diagnostics"][0]["reason"], reason)
        }
    }
}

#[test]
fn inherent_methods_require_an_exact_plain_receiver() {
    let base="struct Cell { level:u8 } impl Cell {fn make(x:u8)->Self{Self{level:x}} fn level(&self)->u8 { self.level }} #[core_contracts::contract(no_panic)] pub fn run(x:u8)->u8{let c=Cell::make(x); c.level()}";
    let (rc, d, _) = evaluate(base, Rules::V05);
    assert_eq!(rc, 0, "{d}");
    let (rc, d, _) = evaluate(
        &base.replace("self.level }", "self.level + 1 }"),
        Rules::V05,
    );
    assert_eq!(rc, 1, "{d}");
    assert_eq!(d["diagnostics"][0]["reason"], "OVERFLOW");
    for def in [
        "struct Other{state:String}",
        "struct Other{state: Vec<u8>}",
        "struct Other{state:u8} impl Drop for Other {fn drop(&mut self){panic!();}}",
    ] {
        let (rc, d, _) = evaluate(
            &format!("{def} #[core_contracts::contract(no_panic)] pub fn run(_obj:Other){{}}"),
            Rules::V05,
        );
        assert_eq!(rc, 2, "{d}");
    }
}

#[test]
fn incomplete_facts_never_certify_or_prove_a_dependent_violation() {
    let decl = "struct Debt; impl Drop for Debt {fn drop(&mut self){panic!()}}";
    let contract = "#[core_contracts::contract(no_panic,no_alloc)] pub fn run(mut x:u8)";
    for (body, code, reason) in [
        ("if x==4 {let _d=Debt;}else{panic!();}", 1, "CUSTOM_DROP"),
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
        let (rc, d, db) = evaluate(&format!("{decl} {contract}{{{body}}}"), Rules::V05);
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
        let (rc, d, _) = evaluate(&src, Rules::V05);
        assert_eq!(rc, 1, "{d}");
        assert_eq!(d["diagnostics"][0]["code"], code, "{d}");
    }
}

#[test]
fn primitive_text_and_plain_error_enums_have_distinct_bindings() {
    let entry="#[core_contracts::contract(no_panic)] pub fn run(s:&str)->Result<(),E>{if s.is_empty(){return Err(E::Empty);}Ok(())}";
    let ty = "#[derive(Clone,Copy)] #[repr(u8)] pub enum E{Empty=1}";
    let (rc, d, _) = evaluate(&format!("use std::str; {ty} {entry}"), Rules::V05);
    assert_eq!(rc, 0, "{d}");
    for shadow in ["struct str;", "use foreign::Word as str;"] {
        assert_eq!(evaluate(&format!("{shadow} {ty} {entry}"), Rules::V05).0, 2);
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
        let (rc, d, db) = evaluate(&src, Rules::V05);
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
    let (rc, d, db) = evaluate(&src, Rules::V05);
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
        let (rc, d, db) = evaluate(&src, Rules::V05);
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
        let (rc, d, db) = evaluate(&src, Rules::V05);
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
    let (code, doc, db) = evaluate(input, Rules::V06);
    assert_eq!(code, 0, "{doc}");
    let root = &db["symbols"]["sample::run"];
    assert_eq!(root["opaque"], false);
    assert_eq!(root["calls"], json!(["sample::adjust"]));
    assert_eq!(root["evidence"], "verified");

    // A local constructor name is insufficient when the payload is opaque.
    let changed = input
        .replace("Range(f32)", "Range(std::io::Error)")
        .replace("adjust(x)", "std::io::Error::other(\"e\")");
    let (code, _, db) = evaluate(&changed, Rules::V06);
    assert_eq!(code, 2);
    assert_eq!(db["symbols"]["sample::run"]["opaque"], true);
    let nested = input.replace("adjust(x)", "std::convert::identity(x)");
    assert_eq!(
        evaluate(&nested, Rules::V06).2["symbols"]["sample::run"]["opaque"],
        true
    );
    assert_eq!(
        evaluate(input, Rules::V05).2["symbols"]["sample::run"]["opaque"],
        true
    );
}
