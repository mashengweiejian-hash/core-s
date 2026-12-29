use serde_json::Value;
use std::process::Command;

fn check_error(args: &[&str], reason: &str) -> Value {
    let output = Command::new(env!("CARGO_BIN_EXE_cargo-core"))
        .arg("check")
        .args(args)
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(3), "{args:?}");
    let body: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(body["status"], "ERROR", "{args:?}");
    assert_eq!(body["diagnostics"][0]["reason"], reason, "{args:?}");
    body
}

#[test]
fn parse_errors_have_no_rule_identity() {
    for rule in ["v0.1", "v0.2", "v0.3", "v0.4", "v0.5", "v0.6", "v0.8"] {
        let body = check_error(&["--rules", rule, "--json", "--bad"], "BAD_ARGUMENT");
        assert!(body.get("rules").is_none(), "{rule}");
    }
    let default = check_error(&["--json", "--bad"], "BAD_ARGUMENT");
    assert!(default.get("rules").is_none());
    for version in ["v0.7", "v0.9"] {
        let reply = check_error(&["--rules", version, "--json"], "BAD_RULES");
        assert!(reply.get("rules").is_none());
    }
    for args in [
        &["--rules", "v1.0", "-p", "sample", "--json"][..],
        &["--rules", "v1.0", "--lib", "--json"],
    ] {
        assert!(check_error(args, "PACKAGE_SELECTION")
            .get("rules")
            .is_none());
    }
    let unsupported = check_error(&["--rules", "v0.7", "--json"], "BAD_RULES");
    assert!(unsupported.get("rules").is_none());
}

#[test]
fn runtime_errors_keep_the_selected_response_shape() {
    let implicit = check_error(
        &["--json", "--manifest-path", "absent/Cargo.toml"],
        "CARGO_METADATA_OR_LOCK",
    );
    assert_eq!(implicit["rules"], "v0.8");
    for rule in ["v0.5", "v0.6", "v0.8"] {
        let body = check_error(
            &[
                "--rules",
                rule,
                "--json",
                "--manifest-path",
                "absent/Cargo.toml",
            ],
            "CARGO_METADATA_OR_LOCK",
        );
        if rule != "v0.5" {
            assert_eq!(body["rules"], rule);
        } else {
            assert!(body.get("rules").is_none());
        }
    }
}
