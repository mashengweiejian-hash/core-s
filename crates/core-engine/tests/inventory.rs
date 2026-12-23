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
    assert_eq!(
        d["diagnostics"][0]["reason"], "UNMODELED_TYPE_OR_DROP",
        "{d}"
    );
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
