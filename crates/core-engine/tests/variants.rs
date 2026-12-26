use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(src: &str, expected: u8, reason: &str) {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "variants-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let file = dir.join("lib.rs");
    fs::write(&file, src).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: file.clone(),
        contract_macro: true,
        deps: Default::default(),
        features: Default::default(),
    };
    let mut report = Report::default();
    check(
        &dir,
        vec![unit],
        &BTreeMap::from([(file.clone(), digest(src))]),
        &Value::Null,
        Rules::V06,
        &mut report,
    );
    fs::remove_file(file).unwrap();
    fs::remove_dir(dir).unwrap();
    let (code, doc) = report.finish("variant");
    assert_eq!(code, expected, "{src}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], reason, "{src}\n{doc}");
    }
}

#[test]
fn only_the_active_variant_binds_in_declaration_order() {
    let src = |value: &str| {
        format!(
            r#"
        enum Message {{ Empty, Width(usize), Label {{ text: &'static str, flag: bool }} }}
        #[core_contracts::contract(no_panic)] pub fn run() {{
            let msg = {value};
            match msg {{
                Message::Width(n) => if n == 0 {{ panic!() }},
                Message::Label {{ flag, text: label }} => if flag && label == "bad" {{ panic!() }},
                Message::Empty => panic!(),
            }}
        }}"#
        )
    };
    probe(&src("Message::Width(1)"), 0, "");
    probe(&src("Message::Empty"), 1, "EXPLICIT_PANIC");
    probe(
        &src(r#"Message::Label { flag: true, text: "bad" }"#),
        1,
        "EXPLICIT_PANIC",
    );
    probe(&src(r#"Message::Label { text: "ok", flag: true }"#), 0, "");
}

#[test]
fn borrowed_self_in_drop_observes_the_selected_variant() {
    let src = |variant: &str| {
        format!(
            "enum Guard {{ On(bool), Off }}
         impl Drop for Guard {{ fn drop(&mut self) {{
            match self {{ Self::On(flag) => if *flag {{ panic!() }}, _ => {{}} }}
         }} }}
         #[core_contracts::contract(no_panic)] pub fn run() {{ let _ = Guard::{variant}; }}"
        )
    };
    probe(&src("Off"), 0, "");
    probe(&src("On(false)"), 0, "");
    probe(&src("On(true)"), 1, "EXPLICIT_PANIC");
}

#[test]
fn pattern_constants_guards_and_partial_moves_fail_closed() {
    probe(
        "const ZERO: u8 = 0; enum E { Value(u8) }
        #[core_contracts::contract(no_panic)] pub fn run() {
          match E::Value(1) { E::Value(ZERO) => {}, _ => panic!() }
        }",
        2,
        "MATCH_BINDING",
    );
    probe(
        "enum E { Value(u8) }
        #[core_contracts::contract(no_panic)] pub fn run(e:E) {
          match e { E::Value(n) if n == 0 => {}, _ => panic!() }
        }",
        2,
        "MATCH_GUARD",
    );
    probe(
        "enum E { Value(String) }
        #[core_contracts::contract(no_panic)] pub fn run(e:E) {
          match e { E::Value(_text) => {} }
        }",
        2,
        "PARTIAL_MOVE",
    );
}
