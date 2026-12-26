//! Hidden calls must participate in both the proof ledger and invalidation.
use super::*;

#[path = "native.rs"]
mod native;

const SOURCE: &str = r#"
    struct Seal {}
    impl Drop for Seal { fn drop(&mut self) { inspect(); } }
    fn inspect() {}
    struct Fuse {}
    impl Drop for Fuse { fn drop(&mut self) { panic!("fuse"); } }
    struct Spare {}
    pub struct Packet { first: Seal, second: Spare }
    #[core_contracts::contract(no_panic)]
    pub fn run(_value: Packet) {}
"#;

// Each change touches a single declaration, leaving the root byte-identical.
// Removing the empty effect keeps PASS but must drop its old call edge.
const CHANGES: [(&str, &str, u8); 6] = [
    ("second: Spare", "second: Fuse", 1),
    ("second: Spare", "second: std::fs::File", 2),
    ("inspect();", "panic!();", 1),
    ("fn inspect() {}", "fn inspect() { panic!(); }", 1),
    (
        "struct Spare {}",
        "struct Spare {} impl Drop for Spare { fn drop(&mut self) { panic!(); } }",
        1,
    ),
    (
        "impl Drop for Seal { fn drop(&mut self) { inspect(); } }",
        "",
        0,
    ),
];

#[test]
fn layout_and_implicit_calls_revoke_and_restore_proofs() {
    let copy = CopyDir::new("destructor-edits");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("drop/heap");
    for (from, to, edited_rc) in CHANGES {
        assert_eq!(SOURCE.matches(from).count(), 1);
        let edited = SOURCE.replace(from, to);
        let mut prior = Value::Null;
        let mut original = None;
        for (input, expected) in [(SOURCE, 0), (edited.as_str(), edited_rc), (SOURCE, 0)] {
            fs::write(dir.join("input.rs"), input).unwrap();
            let (warm, rc, report) = suite.evaluate(&dir, Rules::V06, &prior);
            let (cold, cold_rc, independent) = suite.evaluate(&dir, Rules::V06, &Value::Null);
            assert_eq!(rc, expected, "{from} -> {to}: {report}");
            assert_eq!(rc, cold_rc);
            assert_eq!(report, independent);
            assert_eq!(warm.root_ids, cold.root_ids);
            assert_eq!(warm.database, cold.database);
            assert_eq!(warm.stats["executed"], json!(["sample::run"]));
            assert_eq!(warm.stats["reused"], json!({}));
            if rc == 0 {
                let symbols = &warm.database["symbols"];
                let calls = &symbols["sample::run"]["calls"];
                if input == SOURCE {
                    assert_eq!(*calls, json!(["sample::Seal::<Drop>"]));
                    assert_eq!(
                        symbols["sample::Seal::<Drop>"]["calls"],
                        json!(["sample::inspect"])
                    );
                    assert_eq!(
                        symbols["sample::inspect"]["contexts"],
                        json!(["sample::run"])
                    );
                    let first = original.get_or_insert_with(|| warm.database.clone());
                    assert_eq!(*first, warm.database, "restoration drift: {from}");
                } else {
                    assert_eq!(*calls, json!([]));
                    assert!(symbols.get("sample::Seal::<Drop>").is_none());
                }
                let (unchanged, code, doc) = suite.evaluate(&dir, Rules::V06, &warm.database);
                assert_eq!(code, 0);
                assert_eq!(doc, independent);
                assert_eq!(unchanged.database, cold.database);
                assert_eq!(unchanged.stats["reused"]["sample::run"], "footprint");
            } else {
                let why = if rc == 1 {
                    "EXPLICIT_PANIC"
                } else {
                    "UNMODELED_TYPE_OR_DROP"
                };
                assert_eq!(report["diagnostics"][0]["reason"], why, "{report}");
                assert!(warm.database.is_null());
            }
            prior = warm.database;
        }
    }
}

#[test]
fn destructor_analysis_stays_opt_in() {
    let dir = fixtures();
    let suite = Suite::read(&dir);
    for id in [
        "drop/heap",
        "drop/inactive",
        "moves/wild-place",
        "overwrite/safe",
    ] {
        let case = dir.join(id);
        let (new, rc, report) = suite.evaluate(&case, Rules::V06, &Value::Null);
        assert_eq!(rc, 0, "{id}: {report}");
        let (old, rc, doc) = suite.evaluate(&case, Rules::V05, &new.database);
        let (clean, code, cold) = suite.evaluate(&case, Rules::V05, &Value::Null);
        assert_ne!(rc, 0, "{id}: {doc}");
        assert_eq!((rc, doc), (code, cold));
        assert_eq!(old.database, clean.database);
        assert_eq!(old.stats["reused"], json!({}));
    }
}

// Adjacent probes do not increase the public matrix count. The implicit
// receiver must observe the current field value, including replacement of
// the old value, and an interrupted initializer owns only its live prefix.
const GUARD: &str = r#"
    struct Guard { armed: bool }
    impl Guard { fn read(&self) -> bool { self.armed } }
    impl Drop for Guard { fn drop(&mut self) { if self.armed { panic!("armed"); } } }
    struct Pair { first: Guard, second: Guard }
    impl Drop for Pair { fn drop(&mut self) { panic!("complete"); } }
    #[core_contracts::contract(no_panic)]
    pub fn run()
"#;

const OWNERS: [(&str, u8); 6] = [
    ("let mut g=Guard{armed:true}; g.armed=false;", 0),
    ("let mut g=Guard{armed:true}; g=Guard{armed:false};", 1),
    (
        "let _tmp=Guard{armed:true}.read(); panic!(\"too late\");",
        1,
    ),
    ("let _pair=Pair{first:Guard{armed:true},second:return};", 1),
    ("let _pair=Pair{first:Guard{armed:false},second:return};", 0),
    (
        "let mut g=Guard{armed:true}; let mut moved=g; g=Guard{armed:false}; moved.armed=false;",
        0,
    ),
];

const OBLIGATION: &str = r#"
    enum State { Open, Closed }
    #[core_contracts::contract(resource(state = state, initial = Open, terminal(Closed)))]
    struct Ticket { state: State }
    struct Holder {}
    impl Drop for Holder {
        fn drop(&mut self) {
            let mut ticket = Ticket { state: State::Open };
            // settle here
        }
    }
    #[core_contracts::contract(no_panic)]
    pub fn run() { let _holder = Holder {}; }
"#;

#[test]
fn initialized_values_and_obligations_in_drop() {
    let copy = CopyDir::new("destructor-effects");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("moves/reverse");
    let evaluate = |input: &str, rc: u8, code: &str, owner: &str| {
        fs::write(dir.join("input.rs"), input).unwrap();
        let (_, actual, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        assert_eq!(actual, rc, "{input}: {doc}");
        if rc != 0 {
            let issue = &doc["diagnostics"][0];
            assert_eq!(issue["code"], code, "{doc}");
            assert_eq!(issue["path"][1], owner, "{doc}");
        }
    };
    for (body, rc) in OWNERS {
        let input = format!("{GUARD} {{ {body} }}");
        evaluate(&input, rc, "PANIC", "sample::Guard::<Drop>");
    }
    let paid = OBLIGATION.replace("// settle here", "ticket.state = State::Closed;");
    evaluate(&paid, 0, "", "");
    evaluate(OBLIGATION, 1, "MUST_EXIT", "sample::Holder::<Drop>");
}

// Capture operands at their Rust temporary boundaries. The single panic
// makes the first observable effect unambiguous on the exceptional runs.
const ORDER: &str = r#"
    struct Probe {}
    impl Probe {
        fn yes(&self) -> bool { true }
        fn no(&self) -> bool { false }
    }
    impl Drop for Probe { fn drop(&mut self) { panic!("probe"); } }
    struct Saved {}
    impl Drop for Saved { fn drop(&mut self) {} }
    struct Packet { saved: Saved, flag: bool, last: u8 }
    impl Drop for Packet { fn drop(&mut self) {} }
    struct Guard { armed: bool }
    impl Drop for Guard { fn drop(&mut self) { if self.armed { panic!("armed"); } } }
    fn effect() -> bool { let _rhs = Saved {}; let _b = Box::new(1u8); true }
    fn fail() -> Option<u8> { None }
    fn take(saved: Saved, flag: bool, last: u8) {}
    fn reverse(flag: bool, saved: Saved, last: u8) {}
    #[core_contracts::contract(no_alloc, no_panic)]
    pub fn run() -> Option<()> {
"#;

// Native Rust 2021 events show that an interrupted call or initializer
// drops completed arguments or fields before the borrowed receiver temporary,
// even when Saved was evaluated before Probe. A failed guard does not move
// the binding. L1 conservatively refuses the owned pattern.
const ORDERINGS: [(&str, &[&str]); 6] = [
    ("let _ = Probe {}.yes() && effect();", &["Probe"]),
    ("let _ = Probe {}.no() || effect();", &["Probe"]),
    (
        "take(Saved {}, Probe {}.yes(), fail()?);",
        &["Saved", "Probe"],
    ),
    (
        "reverse(Probe {}.yes(), Saved {}, fail()?);",
        &["Saved", "Probe"],
    ),
    (
        "let _p = Packet { saved: Saved {}, flag: Probe {}.yes(), last: fail()? };",
        &["Saved", "Probe"],
    ),
    (
        "match Some(Guard { armed: true }) {
         Some(_g) if false => (),
         Some(mut g) => g.armed = false,
         None => (),
     }",
        &["Guard"],
    ),
];

fn order_source(body: &str) -> String {
    format!("{ORDER}\n{body}\nSome(())\n}}")
}

#[test]
fn short_circuit_argument_and_guard_drop_scopes() {
    let copy = CopyDir::new("destructor-order");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("moves/reverse");
    for (body, events) in ORDERINGS {
        fs::write(dir.join("input.rs"), order_source(body)).unwrap();
        let (_, rc, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        let d = &doc["diagnostics"][0];
        if events == ["Guard"] {
            assert_eq!(rc, 2, "{body}: {doc}");
            assert_eq!(d["reason"], "OWNED_PATTERN", "{body}: {doc}");
            continue;
        }
        assert_eq!(rc, 1, "{body}: {doc}");
        assert_eq!(d["reason"], "EXPLICIT_PANIC", "{body}: {doc}");
        assert_eq!(d["path"][1], "sample::Probe::<Drop>", "{body}: {doc}");
        let trace: Vec<_> = d["path"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|v| v.as_str()?.strip_prefix("drop sample::"))
            .collect();
        let panic = events.iter().position(|&name| name == "Probe").unwrap();
        assert_eq!(trace, events[..=panic], "{body}: {doc}");
    }
}
