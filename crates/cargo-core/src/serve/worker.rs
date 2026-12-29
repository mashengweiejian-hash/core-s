//! A private worker uses the ordinary Session including its writer lease,
//! tombstone, full Cargo invocation and final snapshot. Its database never
//! travels over the public transport.
use super::{inputs, process, wire::*};
use crate::{Options, Session};
use core_engine::Rules;
use serde_json::{json, Value};
use std::{
    env,
    path::Path,
    process::{Command, ExitCode},
    sync::atomic::AtomicBool,
};

pub(crate) fn entry(mut args: Vec<String>) -> ExitCode {
    let Some(prior) = process::worker_init(&mut args) else {
        return ExitCode::from(3);
    };
    let editor = args.get(2).is_some_and(|a| a == "--editor");
    let pos = 2 + usize::from(editor);
    let receipts = args.get(pos).is_some_and(|v| v == "--receipts");
    let Some(rules) = args.get(1).and_then(|v| Rules::parse(v)) else {
        return ExitCode::from(3);
    };
    if receipts && !rules.supports_v8() {
        return ExitCode::from(3);
    }
    let pos = pos + usize::from(receipts);
    let target = args.get(pos).cloned();
    if args.len() > pos + 2 || target.as_deref().is_some_and(|t| !rules.bare_target(t)) {
        return ExitCode::from(3);
    }
    let (package, features) = if let Some(data) = args.get(pos + 1) {
        if rules != Rules::V10 || !receipts {
            return ExitCode::from(3);
        }
        let Some((pkg, features)) = serde_json::from_str::<Value>(data)
            .ok()
            .as_ref()
            .and_then(super::library)
        else {
            return ExitCode::from(3);
        };
        (Some(pkg), features)
    } else {
        (None, Vec::new())
    };
    let o = Options {
        command: "check".into(),
        json: true,
        agent_v3: receipts,
        display_boundaries: receipts,
        disabled: receipts,
        lib: package.is_some(),
        package,
        features,
        rules,
        target,
        ..Options::default()
    };
    let mut job = Session {
        serving: true,
        ..Session::default()
    };
    if editor {
        if !env::current_dir().is_ok_and(|root| super::lsp::allowed(&root, rules == Rules::V10)) {
            return ExitCode::from(2);
        }
        job.report.diagnostic_index = Some(Value::Null);
    }
    job.run.prior = prior;
    if let Err(e) = job.run(&o) {
        job.error(e)
    }
    if job.stale {
        return ExitCode::from(2);
    }
    if job.pins.is_null() || job.report.fault {
        return ExitCode::from(3);
    }
    let measure = crate::reuse::measuring().then(|| job.run.summary(&job));
    let symbols = job.report.diagnostic_index.take();
    let (code, mut report) = job.report.finish(&job.id);
    if o.bare().is_some() {
        report["platform"] = job.platform;
        report["l2"] = json!({"status":"NOT_RUN","reason":"CROSS_TARGET","executed":false});
    }
    if rules.supports_v6() {
        report["rules"] = json!(rules.name())
    }
    let complete = receipts && job.analysis.database["inventory"]["coverage"]["complete"] == true;
    let mut strict = code;
    if receipts {
        report["schema"] = json!("core.agent.v3");
        if complete {
            report["coverage"] = job.analysis.database["inventory"]["coverage"].clone();
            if o.lib {
                report["coverage"]["scope"] = report["platform"]["scope"].clone();
                if report["coverage"]["R"] == 0 && strict == 0 {
                    strict = 2;
                    report["status"] = json!("UNKNOWN");
                }
            }
            report["roots"] = crate::evidence::projection(&job.analysis.database);
            if code == 0 && report["coverage"]["U"] != 0 {
                strict = 2;
                report["status"] = json!("UNKNOWN");
            } else if code == 0 && report["coverage"]["T"] != 0 {
                strict = 2;
                report["status"] = json!("CONDITIONAL");
            }
        }
        report["workspace_status"] = report["status"].clone();
        report["strict_exit_code"] = json!(strict);
        report["l2"]["executed"] = json!(false);
    }
    let code = strict;
    let db = if code == 0 || complete {
        job.analysis.database
    } else if let Some(rows) = symbols.filter(Value::is_object) {
        json!({"symbols":rows})
    } else {
        Value::Null
    };
    println!(
        "{}",
        json!({"measure":measure,"observations":job.run.next,"pins":job.pins,"report":report,"code":code,"database":db,"change":job.change})
    );
    ExitCode::SUCCESS
}

pub fn run(scope: &Value, prior: &Value, stop: &AtomicBool) -> Reply {
    let root = Path::new(scope["root"].as_str().ok_or(FAILED)?);
    if !inputs::same_image() || !inputs::root_ok(root) {
        return Err(STALE);
    }
    let mut cmd = Command::new(env::current_exe().map_err(|_| FAILED)?);
    cmd.arg("__session_check")
        .arg(scope["rules"].as_str().ok_or(FAILED)?)
        .current_dir(root)
        .env("CARGO_TARGET_DIR", root.join("target"));
    if scope["editor"] == true {
        if !super::lsp::allowed(root, scope["rules"] == "v1.0") {
            return Err(STALE);
        }
        cmd.arg("--editor").env("CARGO_NET_OFFLINE", "true");
    }
    if super::receipts(scope) {
        cmd.arg("--receipts");
    }
    if let Some(t) = scope.get("target") {
        cmd.arg(t.as_str().ok_or(FAILED)?);
    }
    if let Some(v) = scope.get("library") {
        cmd.arg(v.to_string());
    }
    let start = std::time::Instant::now();
    let output = process::capture(&mut cmd, stop, prior).map_err(|_| FAILED)?;
    let process_ns = start.elapsed().as_nanos() as u64;
    match output.status.code() {
        Some(0) => {}
        Some(2) => return Err(STALE),
        _ => return Err(FAILED),
    }
    let mut doc: Value = serde_json::from_slice(&output.stdout).map_err(|_| FAILED)?;
    if crate::reuse::measuring() {
        doc["measure"]["ns"]["process"] = json!(process_ns);
    }
    let report = &doc["report"];
    let code = doc["code"].as_u64().ok_or(FAILED)?;
    if report["schema"]
        != (if super::receipts(scope) {
            "core.agent.v3"
        } else {
            "core.agent.v1"
        })
        || report["command"] != "check"
        || !report["snapshot"]
            .as_str()
            .is_some_and(|s| s.starts_with("s_") && s.len() == 66)
        || (matches!(scope["rules"].as_str(), Some("v0.6" | "v0.8" | "v1.0"))
            && report["rules"] != scope["rules"])
        || scope["target"] != report["platform"]["triple"]
        || scope
            .get("library")
            .is_some_and(|v| v["package"] != report["platform"]["scope"]["selected"]["package"])
        || code > 2
        || (code == 0 && !doc["database"]["symbols"].is_object())
    {
        return Err(FAILED);
    }
    Ok(doc)
}
