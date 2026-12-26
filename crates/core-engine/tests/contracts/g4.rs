//! G4 pairs use a single source edit. The fifth chain changes only a feature.
use super::*;

#[path = "iterator_native.rs"]
mod native;

const ROOT: &str = "sample::run";
const HELPER: &str = "sample::explode";
const EDITS: [(&str, &str, &str, &str); 4] = [
    (
        "lazy/deferred",
        "lazy/consumed",
        "explode(*x));",
        "explode(*x)).any(|b| b);",
    ),
    (
        "search/short",
        "search/later",
        "        true",
        "        false",
    ),
    (
        "reduce/checked",
        "reduce/plain",
        "a.checked_add(*x)",
        "Some(a + *x)",
    ),
    (
        "residual/suffix",
        "residual/panic",
        "return true;",
        "panic!(\"suffix\");",
    ),
];

fn input(dir: &Path, id: &str) -> String {
    fs::read_to_string(dir.join(id).join("input.rs"))
        .unwrap()
        .replace("\r\n", "\n")
}

fn configured(dir: &Path) -> String {
    let consumed = input(dir, "lazy/consumed");
    format!(
        r#"#[cfg(not(feature = "fault"))]
fn explode(_x: u8) -> bool {{ true }}

#[cfg(feature = "fault")]
{consumed}"#
    )
}

fn compare_chain(base: &Path, dir: &Path, original: &str, edit: &str, id: &str, feature: bool) {
    let mut suite = Suite::read(base);
    let want: Expected = load(&base.join(id).join("expected.json"));
    let mut prior = Value::Null;
    let mut initial = None;
    for (source, changed) in [(original, false), (edit, true), (original, false)] {
        if feature && changed {
            suite.features.insert("fault".into());
        } else {
            suite.features.clear();
        }
        fs::write(dir.join("input.rs"), source).unwrap();
        let (warm, rc, doc) = suite.evaluate(dir, Rules::V06, &prior);
        let (cold, code, other) = suite.evaluate(dir, Rules::V06, &Value::Null);
        assert_eq!(rc, code);
        assert_eq!(doc, other);
        assert_eq!(warm.root_ids, cold.root_ids);
        assert_eq!(warm.root_ids, BTreeSet::from([ROOT.into()]));
        assert_eq!(warm.database, cold.database);
        assert_eq!(warm.stats["executed"], json!([ROOT]));
        assert_eq!(warm.stats["reused"], json!({}));
        if changed {
            assert!(matches(&want, &warm, rc, &doc), "{id} cfg={feature}: {doc}");
            for (i, expected) in want.diagnostics.iter().enumerate() {
                assert_eq!(doc["diagnostics"][i]["path"], json!(expected.path_prefix));
            }
            if id == "residual/panic" {
                // A concrete Err followed by one item reaches this site.
                // A widened cursor and accumulator cannot establish a witness.
                assert_eq!(doc["coverage"]["unknown"], 1);
                assert_eq!(doc["diagnostics"][0]["span"], doc["diagnostics"][1]["span"]);
            }
            assert!(warm.database.is_null());
        } else {
            assert_eq!(rc, 0, "{id} cfg={feature}: {doc}");
            assert_eq!(doc["status"], "PASS");
            let first = initial.get_or_insert_with(|| warm.database.clone());
            assert_eq!(*first, warm.database, "restoration drift: {id}");
            let ledger = &warm.database["ledger"]["roots"][ROOT];
            if feature {
                assert_eq!(ledger["edges"], json!([[ROOT, HELPER]]));
                assert_eq!(ledger["visited"], json!([HELPER, ROOT]));
            } else if id == "lazy/consumed" {
                assert_eq!(ledger["edges"], json!([]));
                assert_eq!(ledger["visited"], json!([ROOT]));
            }
            let (hit, code, repeated) = suite.evaluate(dir, Rules::V06, &warm.database);
            assert_eq!(code, 0);
            assert_eq!(repeated, doc);
            assert_eq!(hit.database, cold.database);
            assert_eq!(hit.stats["reused"][ROOT], "footprint");
        }
        prior = warm.database;
    }
}

#[test]
fn iterator_edits_revoke_and_restore_proofs() {
    let copy = CopyDir::new("iter-edits");
    let case = copy.0.join("lazy/deferred");
    let base = fixtures();
    for (safe, changed, from, to) in EDITS {
        let source = input(&base, safe);
        assert_eq!(source.matches(from).count(), 1, "{safe}");
        let edited = source.replace(from, to);
        assert_eq!(edited, input(&base, changed));
        compare_chain(&base, &case, &source, &edited, changed, false);
    }
    // The same bytes must resolve the callback against a different cfg set.
    let source = configured(&base);
    compare_chain(&base, &case, &source, &source, "lazy/consumed", true);
}

#[test]
fn lazy_and_search_support_stays_opt_in() {
    let base = fixtures();
    let suite = Suite::read(&base);
    for id in [
        "lazy/deferred",
        "search/any",
        "search/enumerate",
        "residual/suffix",
    ] {
        let dir = base.join(id);
        let (current, rc, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        assert_eq!(rc, 0, "{id}: {report}");
        let (warm, rc, doc) = suite.evaluate(&dir, Rules::V05, &current.database);
        let (cold, code, other) = suite.evaluate(&dir, Rules::V05, &Value::Null);
        assert_eq!(rc, 2, "{id}: {doc}");
        assert_eq!(rc, code);
        assert_eq!(doc, other);
        assert_eq!(doc["status"], "UNKNOWN");
        assert_eq!(
            doc["diagnostics"][0]["reason"], "UNSUPPORTED_EXPRESSION",
            "{id}: {doc}"
        );
        assert_eq!(warm.root_ids, cold.root_ids);
        assert_eq!(warm.database, cold.database);
        assert!(warm.database.is_null());
        assert_eq!(warm.stats["executed"], json!([ROOT]));
        assert_eq!(warm.stats["reused"], json!({}));
    }
}

const BRANCHES: &str = r#"
    #[core_contracts::contract(no_alloc, no_panic)]
    pub fn run(xs: &[u8], consume: bool) {
        if consume {
            let _ = xs.iter().map(|x| *x).any(|n| {
                if n == 1 { panic!("one"); }
                false
            });
        } else {
            let _ = xs.iter().fold(0u8, |a, x| a.wrapping_add(*x));
        }
    }
"#;

#[test]
fn opaque_fold_does_not_hide_a_reachable_callback_violation() {
    let copy = CopyDir::new("iter-branches");
    let dir = copy.0.join("lazy/deferred");
    let suite = Suite::read(&copy.0);
    let (safe, rc, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 0, "{doc}");
    fs::write(dir.join("input.rs"), BRANCHES).unwrap();
    let (warm, rc, doc) = suite.evaluate(&dir, Rules::V06, &safe.database);
    let (cold, code, other) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 1, "{doc}");
    assert_eq!(rc, code);
    assert_eq!(doc, other);
    assert_eq!(warm.root_ids, cold.root_ids);
    assert_eq!(warm.database, cold.database);
    assert_eq!(warm.stats["reused"], json!({}));
    let issues = doc["diagnostics"].as_array().unwrap();
    assert_eq!(issues.len(), 3, "{doc}");
    assert_eq!(doc["coverage"]["unknown"], 2);
    assert_eq!(issues[0]["code"], "PANIC");
    assert_eq!(issues[0]["evidence"], "static_path");
    assert_eq!(issues[0]["reason"], "EXPLICIT_PANIC");
    assert_eq!(
        issues[0]["path"],
        json!([
            ROOT,
            "consume=true",
            "if@4=true",
            "xs.len Greater 0",
            "iter: first",
            "xs[0] Equal 1",
            "if@6=true"
        ])
    );
    assert_eq!(issues[1]["code"], "UNKNOWN");
    assert_eq!(issues[1]["evidence"], "incomplete");
    assert_eq!(issues[1]["reason"], "ITERATOR_CHAIN");
    assert_eq!(
        issues[1]["path"],
        json!([ROOT, "consume=false", "if@4=false"])
    );
    // Two nonmatching concrete items permit a further read. In the
    // induction step, that read is fresh and cannot witness a violation.
    assert_eq!(issues[2]["span"], issues[0]["span"]);
    assert_eq!(issues[2]["code"], "UNKNOWN");
    assert_eq!(issues[2]["evidence"], "incomplete");
    assert_eq!(issues[2]["reason"], "UNPROVEN_REACHABILITY");
    assert_eq!(
        issues[2]["path"],
        json!([
            ROOT,
            "consume=true",
            "if@4=true",
            "xs.len Greater 0",
            "iter: first",
            "xs[0] Less 1",
            "if@6=false",
            "xs.len Greater 1",
            "iter: next",
            "xs[1] Less 1",
            "if@6=false",
            "xs.len Greater 2",
            "iter: arbitrary successor i < len",
            "@2:read Equal 1",
            "if@6=true"
        ])
    );
}

// The receiver already owns Guard when an argument exits the expression.
// Neither an item nor a completed Take value is required for this drop.
const INTERRUPTED: &str = r#"struct Guard {}
impl Drop for Guard { fn drop(&mut self) { panic!("interrupted"); } }
fn absent() -> Option<usize> { None }
#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> Option<()> {
    let guard = Guard {};
    let _ = xs.iter().map(move |x| { let _ = &guard; *x }).take(absent()?);
    Some(())
}
"#;

#[test]
fn interrupted_take_drops_the_initialized_receiver() {
    let copy = CopyDir::new("iter-receiver");
    let dir = copy.0.join("lazy/deferred");
    let suite = Suite::read(&copy.0);
    fs::write(dir.join("input.rs"), INTERRUPTED).unwrap();
    let (check, rc, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 1, "{doc}");
    assert_eq!(doc["coverage"]["unknown"], 0);
    assert!(check.database.is_null());
    let issues = doc["diagnostics"].as_array().unwrap();
    assert_eq!(issues.len(), 1, "{doc}");
    assert_eq!(issues[0]["code"], "PANIC");
    assert_eq!(issues[0]["reason"], "EXPLICIT_PANIC");
    assert_eq!(
        issues[0]["path"],
        json!([
            ROOT,
            "sample::Guard::<Drop>",
            "?@7 None",
            "drop sample::Guard"
        ])
    );
}
