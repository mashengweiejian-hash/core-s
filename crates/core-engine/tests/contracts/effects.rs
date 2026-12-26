//! Independent Rust controls for every extension case and reversible edits.
use super::*;

fn source(base: &Path, id: &str) -> String {
    fs::read_to_string(base.join(id).join("input.rs"))
        .unwrap()
        .replace("\r\n", "\n")
}

#[test]
fn effect_edits_revoke_and_restore() {
    let base = fixtures();
    let suite = Suite::read(&base);
    let copy = CopyDir::new("effect-edits");
    for (safe, broken, from, to) in [
        (
            "dimensions/table",
            "dimensions/short",
            "BASE: usize = 2",
            "BASE: usize = 1",
        ),
        (
            "copy-tuple/copied",
            "copy-tuple/overflow",
            "\n    lo\n",
            "\n    lo + 1\n",
        ),
        (
            "conversion/lazy",
            "conversion/eager",
            "ok_or_else(fail)",
            "ok_or(fail())",
        ),
        ("float/ordered", "float/unordered", "x < x", "x != x"),
    ] {
        let dir = copy.0.join(safe);
        let mut ledger = Value::Null;
        let mut initial = Value::Null;
        let original = source(&base, safe);
        assert_eq!(original.replacen(from, to, 1), source(&base, broken));
        for id in [safe, broken, safe] {
            let want: Expected = load(&base.join(id).join("expected.json"));
            fs::write(dir.join("input.rs"), source(&base, id)).unwrap();
            let (warm, rc, doc) = suite.evaluate(&dir, Rules::V06, &ledger);
            let (cold, code, oracle) = suite.evaluate(&dir, Rules::V06, &Value::Null);
            assert_eq!(rc, code);
            assert_eq!(doc, oracle);
            assert_eq!(warm.root_ids, cold.root_ids);
            assert_eq!(warm.database, cold.database);
            assert_eq!(warm.stats["reused"], json!({}));
            assert_eq!(warm.stats["executed"], json!(["sample::run"]));
            assert!(matches(&want, &warm, rc, &doc), "{id} {doc}");
            for (i, d) in want.diagnostics.iter().enumerate() {
                assert_eq!(doc["diagnostics"][i]["path"], json!(d.path_prefix));
            }
            if id == safe {
                if initial.is_null() {
                    initial = warm.database.clone();
                }
                assert_eq!(rc, 0);
                assert_eq!(warm.database, initial);
                let (hit, code, again) = suite.evaluate(&dir, Rules::V06, &warm.database);
                assert_eq!(code, 0);
                assert_eq!(again, doc);
                assert_eq!(hit.stats["reused"]["sample::run"], "footprint");
            } else {
                assert_eq!(rc, 1);
                assert!(warm.database.is_null());
            }
            ledger = warm.database;
        }
    }
}

fn probe(id: &str) -> &'static str {
    match id {
        "float/math"=> "for x in [0.,-0.,f64::INFINITY,f64::NEG_INFINITY,f64::NAN,f64::MAX,f64::MIN_POSITIVE,1.] { let _ = run(x); }",
        "float/ordered"=>"for x in [0.,-0.,f32::INFINITY,f32::NEG_INFINITY,f32::NAN] { run(x); }",
        "float/unordered"=>"run(0.); run(-0.); run(f32::INFINITY); assert!(std::panic::catch_unwind(||run(f32::NAN)).is_err());",
        "float/clamp"=>"assert_eq!(run(3.),1.); assert!(run(f64::NAN).is_nan());",
        "const-bits/bounded"=>"for x in [0,1,2,3,u64::MAX,1<<63] { assert_eq!(run(x^(x>>1)),x); }",
        "const-bits/shift"=>"assert_eq!(run(1,7),128); assert!(std::panic::catch_unwind(||run(1,255)).is_err());",
        "const-bits/derived"=>"assert_eq!(run(2,0),1); assert!(std::panic::catch_unwind(||run(2,8)).is_err());",
        "copy-tuple/copied"=>"assert_eq!(run(Pair(255,0)),255);",
        "copy-tuple/overflow"=>"assert!(std::panic::catch_unwind(||run(Pair(255,0))).is_err());",
        "copy-tuple/owner"=>"assert_eq!(run(Pair(String::from(\"abc\"),42)),42);",
        "dimensions/table"=>"assert_eq!(run(&[0, 1, 7]),7);",
        "dimensions/short"=>"assert!(std::panic::catch_unwind(||run(&[0, 1])).is_err());",
        "dimensions/generic"=>"assert_eq!(run(&[7,1,2,3]),7);",
        "conversion/lazy"=>"assert!(matches!(run(9),Ok(9)));",
        "conversion/eager"=>"assert!(std::panic::catch_unwind(||run(9)).is_err());",
        "conversion/widen"=>"assert_eq!(run(Err(255)),Err(255u16));assert_eq!(run(Ok(7)),Ok(7));",
        "conversion/callback"=>"assert!(matches!(run(Err(7)),Err(Other(7))));",
        "reductions/reborrow"=>"assert_eq!(run(&mut []),None);assert_eq!(run(&mut [0,2,255,7]),Some(255));",
        "reductions/mapper"=>"assert_eq!(run(&[]),None);assert!(std::panic::catch_unwind(||run(&[1])).is_err());",
        "reductions/range"=>"assert_eq!(run(0),None);assert_eq!(run(4),Some(3));",
        _=>panic!("missing original Rust control for {id}"),
    }
}

#[test]
fn native_extension_witnesses() {
    let copy = CopyDir::new("native-effects");
    let base = fixtures();
    let mut script = String::new();
    for id in &Suite::read(&base).cases {
        if !EXTENSIONS.contains(&id.split_once('/').unwrap().0) {
            continue;
        }
        let name = id.replace(['/', '-'], "_");
        let body = source(&base, id)
            .lines()
            .filter(|l| !l.starts_with("#[core_contracts::contract("))
            .collect::<Vec<_>>()
            .join("\n");
        let test = probe(id);
        script.push_str(&format!(
            "mod {name} {{\n{body}\n#[test] fn control() {{ {test} }} }}\n"
        ));
    }
    run_native_with(&copy.0, "effects", script, &["-C", "overflow-checks=yes"]);
}
