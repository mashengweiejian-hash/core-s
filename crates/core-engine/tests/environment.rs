//! Direct L1 tests. No process environment is changed or inspected.
use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(rules: Rules, source: &str, expected: u8) -> Value {
    probe_features(rules, source, expected, &[])
}

fn probe_features(rules: Rules, source: &str, expected: u8, features: &[&str]) -> Value {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "env-summary-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let src = dir.join("lib.rs");
    fs::write(&src, source).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: src.clone(),
        contract_macro: true,
        deps: Default::default(),
        features: features.iter().map(|s| (*s).to_owned()).collect(),
    };
    let mut report = Report::default();
    check(
        &dir,
        vec![unit],
        &BTreeMap::from([(src.clone(), digest(source))]),
        &Value::Null,
        rules,
        &mut report,
    );
    fs::remove_file(src).unwrap();
    fs::remove_dir(dir).unwrap();
    let (code, doc) = report.finish("environment");
    assert_eq!(code, expected, "{source}\n{doc}");
    doc["diagnostics"].clone()
}

#[test]
fn exact_imports_and_supported_keys_only() {
    let source = r#"
        use std::env::{self, var_os as read};
        #[core_contracts::contract(no_panic)]
        pub fn run() -> bool {
            let first = read("FIRST_KEY");
            if first.is_none() { return false; }
            first.unwrap() == env::var_os("SECOND_KEY").unwrap_or_default()
        }
    "#;
    probe(Rules::V06, source, 0);
    probe(Rules::V05, source, 2);
    let diagnostics = probe(
        Rules::V06,
        r#"
        fn var_os(_key: &str) -> Option<std::ffi::OsString> { panic!() }
        #[core_contracts::contract(no_panic)]
        fn run() { let _ = var_os("KEY"); }
    "#,
        1,
    );
    assert_eq!(diagnostics[0]["reason"], "EXPLICIT_PANIC");
    let diagnostics = probe(
        Rules::V06,
        r#"
        mod local {
            pub fn var_os(_key: &str) -> Option<std::ffi::OsString> { panic!() }
        }
        use crate::local as env;
        #[core_contracts::contract(no_panic)]
        fn run() { let _ = env::var_os("KEY"); }
    "#,
        2,
    );
    assert_eq!(diagnostics[0]["reason"], "MISSING_CONTRACT");
    for key in ["name", r#""A=B""#, r#""A\0B""#] {
        let diagnostics = probe(
            Rules::V06,
            &format!(
                r#"
            #[core_contracts::contract(no_panic)]
            fn run(name: &str) {{ let _ = std::env::var_os({key}); }}
        "#
            ),
            2,
        );
        assert_eq!(diagnostics[0]["reason"], "ENV_KEY");
    }
}

#[test]
fn independent_reads_never_forge_a_fixed_environment_witness() {
    let diagnostics = probe(
        Rules::V06,
        r#"
        #[core_contracts::contract(no_panic)]
        fn run() {
            let x = std::env::var_os("NAME").unwrap_or_default();
            let y = std::env::var_os("NAME").unwrap_or_default();
            if x != y { panic!("changed") }
        }
    "#,
        2,
    );
    assert_eq!(diagnostics[0]["reason"], "UNPROVEN_REACHABILITY");
}

#[test]
fn unicode_pair_respects_order_and_reaches_only_the_bound_formatter() {
    let diagnostics = probe(
        Rules::V06,
        r#"
        use std::env as config;
        fn check() {
            match (config::var("LEFT"), config::var("RIGHT")) {
                (Ok(_), Ok(_)) => (),
                (Err(config::VarError::NotPresent), _) | (_, Err(config::VarError::NotPresent)) => (),
                (Err(config::VarError::NotUnicode(raw)), _) |
                    (_, Err(config::VarError::NotUnicode(raw))) => panic!("bad data: {:?}", raw),
            }
        }
        #[core_contracts::contract(no_panic)]
        fn run() {
            let left = config::var_os("LEFT").unwrap_or_default();
            let right = config::var_os("RIGHT").unwrap_or_default();
            if left == right { return; }
            check();
        }
    "#,
        if cfg!(unix) { 1 } else { 2 },
    );
    if cfg!(unix) {
        assert_eq!(diagnostics[0]["code"], "PANIC");
        let trace = diagnostics[0]["path"].as_array().unwrap();
        for step in [
            "std::env::var_os(LEFT)=NonUnicode(1)",
            "std::env::var_os(RIGHT)=Unicode(1)",
            "std::env::var(LEFT)=NonUnicode(1)",
            "std::env::var(RIGHT)=Unicode(1)",
            "panic! standard formatting",
        ] {
            assert!(trace.iter().any(|s| s == step), "{diagnostics}");
        }
    }
    probe(
        Rules::V06,
        r#"
        use std::env::{var, VarError as E};
        #[core_contracts::contract(no_panic)]
        fn run() {
            match (var("KEY_A"), var("KEY_B")) {
                (Err(E::NotPresent), _) | (_, Err(E::NotPresent)) => (),
                (Err(E::NotUnicode(_)), Err(E::NotPresent)) => panic!("hidden"),
                _ => (),
            }
        }
    "#,
        0,
    );
}

#[test]
fn owned_environment_result_is_not_allocation_free() {
    let diagnostics = probe(
        Rules::V06,
        r#"
        #[core_contracts::contract(no_alloc)]
        fn run() { let _ = ::std::env::var("ANY_KEY"); }
    "#,
        1,
    );
    assert_eq!(diagnostics[0]["code"], "ALLOC");
    assert_eq!(diagnostics[0]["reason"], "ENV_OWNED_VALUE");
}

#[test]
fn skipped_map_does_not_authorize_arbitrary_default() {
    probe(
        Rules::V06,
        r#"
        #[derive(Default)]
        struct Other;
        #[core_contracts::contract(no_panic)]
        fn run() {
            let input = std::env::var_os("INPUT");
            if input.is_none() {
                let _ = input.map(|_| Other).unwrap_or_default();
            }
        }
    "#,
        2,
    );
}

#[test]
fn formatted_panic_requires_safe_reachable_primitive_operands() {
    let source = r#"
        #[core_contracts::contract(no_panic)]
        fn run(n:u8) {
            if n == 9 { panic!("{{value}} {} {:?}", n, true); }
        }
    "#;
    let diagnostics = probe(Rules::V06, source, 1);
    assert_eq!(diagnostics[0]["reason"], "EXPLICIT_PANIC");
    probe(Rules::V05, source, 2);
    probe(Rules::V06, &source.replace("n == 9", "n < 9 && n > 9"), 0);
    for body in [
        r#"panic!("{}", effect())"#,
        r#"panic!("{:?}", value)"#,
        r#"panic!("{:08x}", 42)"#,
    ] {
        let diagnostics = probe(
            Rules::V06,
            &format!(
                r#"
            #[derive(Debug)]
            struct Other;
            fn effect()->u8 {{ 1 }}
            #[core_contracts::contract(no_panic)]
            fn run() {{ let value = Other; {body} }}
        "#
            ),
            2,
        );
        assert!(
            diagnostics[0]["reason"]
                .as_str()
                .unwrap()
                .starts_with("PANIC_FORMAT"),
            "{diagnostics}"
        );
    }
}

#[test]
fn environment_identity_requires_a_unique_active_standard_import() {
    let source = r#"
        #[cfg(not(feature="alternate"))]
        use std::env::var_os as read;
        #[cfg(feature="alternate")]
        use crate::other as read;
        fn other(_key: &str) -> Option<std::ffi::OsString> { panic!() }
        #[core_contracts::contract(no_panic)]
        fn run() { let _ = read("VALUE"); }
    "#;
    probe(Rules::V06, source, 0);
    let diagnostics = probe_features(Rules::V06, source, 1, &["alternate"]);
    assert_eq!(diagnostics[0]["reason"], "EXPLICIT_PANIC");
    // Unsupported platform cfg is never guessed, even on the matching host.
    for (declaration, reason) in [
        ("#![no_std] use std::env;", "NO_STD_PATH"),
        ("#[cfg(unix)] use std::env;", "UNSUPPORTED_ATTRIBUTE"),
        ("mod std { pub mod env {} } use std::env;", "SHADOWED_NAME"),
    ] {
        let diagnostics = probe(
            Rules::V06,
            &format!(
                r#"
                {declaration}
                #[core_contracts::contract(no_panic)]
                fn run() {{ let _ = env::var_os("VALUE"); }}
            "#
            ),
            2,
        );
        assert_eq!(diagnostics[0]["reason"], reason, "{diagnostics}");
    }
}

#[test]
fn only_case_sensitive_hosts_have_a_fixed_witness_for_case_only_key_changes() {
    let diagnostics = probe(
        Rules::V06,
        r#"
        #[core_contracts::contract(no_panic)]
        fn run() {
            let first = std::env::var_os("sample_key");
            let second = std::env::var_os("SAMPLE_KEY");
            if first.is_none() && second.is_some() { panic!() }
        }
    "#,
        if cfg!(windows) { 2 } else { 1 },
    );
    if cfg!(windows) {
        assert_eq!(diagnostics[0]["reason"], "UNPROVEN_REACHABILITY");
    } else {
        assert_eq!(diagnostics[0]["reason"], "EXPLICIT_PANIC");
    }
}
