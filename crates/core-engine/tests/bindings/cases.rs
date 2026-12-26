//! Exercise proof reuse on one unchanged path. A changed binding must invalidate the old proof.
use super::*;

#[test]
fn binding_edits_invalidate_and_restore() {
    let copy = CopyDir::new("binding-edits");
    let suite = Suite::read(&copy.0);
    for (id, from, to) in [
        ("concrete/buffer", "run(dst: &mut Buffer", "run(dst: &mut Fuse"),
        ("qualified/trait-safe", "self.value = byte;", "panic!();"),
        (
            "shadowing/inherent-safe",
            "impl Buffer {\n    fn put(&mut self, byte: u8) {\n        self.value = byte;\n    }\n}",
            "",
        ),
        (
            "impl-set/unrelated",
            "trait Audit",
            "impl Buffer { fn put(&mut self, byte: u8) { panic!(); } }\ntrait Audit",
        ),
    ] {
        let dir = copy.0.join(id);
        let src = dir.join("input.rs");
        let original = fs::read_to_string(&src).unwrap().replace("\r\n", "\n");
        assert_eq!(original.matches(from).count(), 1, "{id}");
        let edit = original.replace(from, to);
        let mut prior = Value::Null;
        for (content, status) in [(&original, "PASS"), (&edit, "REJECT"), (&original, "PASS")] {
            fs::write(&src, content).unwrap();
            let (cold, exit, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
            let (hot, hot_exit, hot_report) = suite.evaluate(&dir, Rules::V06, &prior);
            assert_eq!(report["status"], status, "{id}: {report}");
            assert_eq!(hot_exit, exit, "{id}");
            assert_eq!(hot_report, report, "{id}");
            assert_eq!(hot.root_ids, cold.root_ids, "{id}");
            assert_eq!(hot.database, cold.database, "{id}");
            if status == "REJECT" {
                assert_eq!(exit, 1);
                assert_eq!(report["diagnostics"][0]["reason"], "EXPLICIT_PANIC");
                assert_eq!(hot.stats["reused"], json!({}));
                assert_eq!(hot.stats["executed"], json!(["sample::run"]));
            } else {
                assert_eq!(exit, 0);
                let (unchanged, code, doc) = suite.evaluate(&dir, Rules::V06, &hot.database);
                assert_eq!(code, 0);
                assert_eq!(doc, report);
                assert_eq!(unchanged.database, cold.database);
                assert_eq!(unchanged.stats["reused"]["sample::run"], "footprint");
            }
            prior = hot.database;
        }
    }
}

// Compile every new Rust input together, removing only the inert SDK marker.
// For the supported rows the expected semantics are independent of L1:
// a single scalar write or an unconditional panic in the selected body.
// The executable witnesses reachability; finite examples do not prove PASS.
#[test]
fn native_dispatch_witnesses() {
    use std::process::Command;

    let copy = CopyDir::new("native-dispatch");
    let suite = Suite::read(&copy.0);
    let mut source = String::new();
    let mut cases = 0;
    for id in &suite.cases {
        if !BINDINGS.contains(&id.split_once('/').unwrap().0) {
            continue;
        }
        let dir = copy.0.join(id);
        let input = fs::read_to_string(dir.join("input.rs")).unwrap();
        let expected: Expected = load(&dir.join("expected.json"));
        let marker = "#[core_contracts::contract(no_panic)]";
        assert_eq!(input.matches(marker).count(), 1, "{id}");
        let body = input.replace(marker, "");
        source.push_str(&format!("mod case_{cases} {{\n{body}\n"));
        if expected.status != "UNKNOWN" {
            let name = if id == "concrete/fuse" {
                "Fuse"
            } else {
                "Buffer"
            };
            let witness = match expected.status.as_str() {
                "PASS" => "run(&mut dst, 19); assert_eq!(dst.value, 19);",
                "REJECT" => "run(&mut dst, 19);",
                _ => panic!("invalid fixture status for {id}"),
            };
            if expected.status == "REJECT" {
                source.push_str("#[should_panic]\n");
            }
            source.push_str(&format!(
                "#[test] fn witness() {{ let mut dst = {name} {{ value: 0 }}; {witness} }}\n"
            ));
        }
        source.push_str("}\n");
        cases += 1;
    }
    assert!(cases >= 12);
    let input = copy.0.join("dispatch.rs");
    let exe = copy
        .0
        .join(format!("dispatch{}", std::env::consts::EXE_SUFFIX));
    fs::write(&input, source).unwrap();
    let rustc = std::env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
    let compiled = Command::new(rustc)
        .args(["--edition=2021", "--test"])
        .arg(input)
        .arg("-o")
        .arg(&exe)
        .output()
        .unwrap();
    assert!(
        compiled.status.success(),
        "{}",
        String::from_utf8_lossy(&compiled.stderr)
    );
    let tested = Command::new(exe).output().unwrap();
    assert!(
        tested.status.success(),
        "{}",
        String::from_utf8_lossy(&tested.stdout)
    );
}

// These are index-only probes. In particular the ambiguous method call is
// deliberately invalid Rust; the public matrix above uses compiling inputs.
#[test]
fn ambiguous_method_invalidates_existing_evidence() {
    let copy = CopyDir::new("ambiguous-method");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("impl-set/unrelated");
    let src = dir.join("input.rs");
    let original = fs::read_to_string(&src).unwrap();
    let (pass, rc, _) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 0);
    let ambiguous = original
        + r#"
        trait AlsoSink { fn put(&mut self, byte: u8); }
        impl AlsoSink for Buffer { fn put(&mut self, byte: u8) { panic!(); } }
    "#;
    fs::write(src, ambiguous).unwrap();
    for prior in [&pass.database, &Value::Null] {
        let (result, rc, report) = suite.evaluate(&dir, Rules::V06, prior);
        assert_eq!(rc, 2, "{report}");
        assert_eq!(report["diagnostics"][0]["reason"], "AMBIGUOUS_METHOD");
        assert!(result.database.is_null());
    }
}

#[test]
fn instance_and_depth_limits_do_not_truncate_successfully() {
    let copy = CopyDir::new("generic-limits");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("concrete/buffer");
    let src = dir.join("input.rs");
    let input = fs::read_to_string(&src).unwrap();
    let (defs, _) = input.split_once("fn emit<").unwrap();
    for (nested, max, reason) in [
        (true, 8, "GENERIC_DEPTH_LIMIT"),
        (false, 32, "GENERIC_INSTANCE_LIMIT"),
    ] {
        let mut prior = Value::Null;
        for n in [max, max + 1, max] {
            let mut program = defs.to_owned();
            let mut body = String::new();
            for i in 0..n {
                let call = if nested && i > 0 {
                    format!("emit_{}(dst, byte)", i - 1)
                } else {
                    "dst.put(byte)".to_owned()
                };
                program.push_str(&format!(
                    "fn emit_{i}<T: Sink>(dst: &mut T, byte: u8) {{ {call}; }}\n"
                ));
                if !nested || i == n - 1 {
                    body.push_str(&format!("emit_{i}(dst, byte);\n"));
                }
            }
            program.push_str(&format!(
                "#[core_contracts::contract(no_panic)]\npub fn run(dst: &mut Buffer, byte: u8) {{ {body} }}"
            ));
            fs::write(&src, program).unwrap();
            let (hot, rc, doc) = suite.evaluate(&dir, Rules::V06, &prior);
            let (cold, cold_rc, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
            assert_eq!(rc, cold_rc);
            assert_eq!(doc, report);
            assert_eq!(hot.database, cold.database);
            if n == max {
                assert_eq!(rc, 0, "{reason} at {n}: {doc}");
            } else {
                assert_eq!(rc, 2, "{reason} at {n}: {doc}");
                assert_eq!(doc["diagnostics"][0]["reason"], reason, "{doc}");
                assert!(hot.database.is_null());
            }
            prior = hot.database;
        }
    }
}

#[test]
fn two_concrete_receivers_share_a_helper_but_not_its_proof() {
    let copy = CopyDir::new("generic-pair");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("concrete/buffer");
    let src = dir.join("input.rs");
    let input = fs::read_to_string(&src).unwrap();
    let (safe, rc, _) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 0);
    let body = input
        .replace(
            "run(dst: &mut Buffer,",
            "run(dst: &mut Buffer, bad: &mut Fuse,",
        )
        .replace("emit(dst, byte);", "emit(dst, byte); emit(bad, byte);");
    fs::write(src, body).unwrap();
    for prior in [&safe.database, &Value::Null] {
        let (result, rc, doc) = suite.evaluate(&dir, Rules::V06, prior);
        assert_eq!(rc, 1, "{doc}");
        let issue = &doc["diagnostics"][0];
        assert_eq!(issue["reason"], "EXPLICIT_PANIC");
        assert_eq!(
            issue["path"],
            json!([
                "sample::run",
                "sample::emit::<sample::Fuse>",
                "<sample::Fuse as sample::Sink>::put"
            ])
        );
        assert!(result.database.is_null());
    }
}

#[test]
fn concrete_summary_tracks_reachable_implementation_even_when_both_pass() {
    let copy = CopyDir::new("generic-summary");
    let suite = Suite::read(&copy.0);
    let dir = copy.0.join("concrete/buffer");
    let src = dir.join("input.rs");
    let original = fs::read_to_string(&src).unwrap();
    let edited = original.replacen("self.value = byte;", "self.value = 0;", 1);
    assert_ne!(edited, original);
    let mut prior = Value::Null;
    let mut versions = Vec::new();
    for code in [&original, &edited, &original] {
        fs::write(&src, code).unwrap();
        let (cold, exit, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        let (hot, rc, doc) = suite.evaluate(&dir, Rules::V06, &prior);
        assert_eq!(exit, 0, "{report}");
        assert_eq!(rc, exit);
        assert_eq!(doc, report);
        assert_eq!(hot.database, cold.database);
        let instances = &hot.database["symbols"]["sample::emit"]["instances"];
        let instance = &instances["sample::emit::<sample::Buffer>"];
        assert_eq!(instances.as_object().unwrap().len(), 1);
        assert_eq!(instance["version"], 1);
        assert_eq!(instance["definition"], "sample::emit");
        assert_eq!(instance["ty"], "sample::Buffer");
        assert_eq!(instance["bound"], "sample::Sink");
        assert_eq!(instance["rules"], "v0.6");
        assert_eq!(
            instance["calls"],
            json!(["<sample::Buffer as sample::Sink>::put"])
        );
        let key = instance["key"].as_str().unwrap();
        assert!(key.len() == 64 && key.bytes().all(|b| b.is_ascii_hexdigit()));
        versions.push(key.to_owned());
        prior = hot.database;
    }
    assert_ne!(versions[0], versions[1]);
    assert_eq!(versions[0], versions[2]);
}
