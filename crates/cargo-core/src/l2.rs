//! Only reached after verified L1. Bind one standard integration test by
//! Cargo's package id, target kind/name, actual feature set and source path.
use crate::{
    agent,
    native::Channel,
    options::Options,
    project::{features, Project},
    snapshot::Snapshot,
};
use core_engine::digest;
use core_verify::{load, save, Request, Result};
use serde_json::{json, Value};
use std::{path::PathBuf, process::Command};

pub struct Outcome {
    pub code: u8,
    pub status: &'static str,
    pub data: Value,
}
fn compile(p: &Project, o: &Options, s: &Snapshot, lib: &str) -> Result<PathBuf> {
    let (pkg, name, dir) = p.adapters.get(lib).ok_or("NO_ADAPTER")?;
    let channel = Channel::open(&p.target, &s.id).map_err(|_| "NATIVE_CHANNEL")?;
    let mut cmd = Command::new(std::env::var_os("CARGO").unwrap_or_else(|| "cargo".into()));
    cmd.args([
        "test",
        "--frozen",
        "--no-run",
        "--test",
        "core_verify",
        "--message-format=json",
        "-p",
        name,
    ])
    .args(&o.features);
    channel.configure(&mut cmd);
    if o.release {
        cmd.arg("--release");
    }
    if let Some(t) = &o.target {
        cmd.arg("--target").arg(t);
    }
    if let Some(path) = &o.manifest {
        cmd.arg("--manifest-path").arg(path);
    }
    let out = crate::timed::output(cmd, o).map_err(|_| "ADAPTER_BUILD_IO")?;
    if !out.status.success() {
        return Err("ADAPTER_BUILD_FAILED");
    }
    let mut binary = None;
    for line in out.stdout.split(|b| *b == b'\n').filter(|l| !l.is_empty()) {
        let e: Value = serde_json::from_slice(line).map_err(|_| "ADAPTER_CARGO_PROTOCOL")?;
        if e["reason"] != "compiler-artifact" {
            continue;
        }
        let id = e["package_id"].as_str().ok_or("ARTIFACT_ID")?;
        if let Some(expected) = p.features.get(id) {
            if &features(&e["features"]).map_err(|_| "ADAPTER_FEATURES")? != expected {
                return Err("ADAPTER_FEATURES");
            }
        }
        let t = &e["target"];
        if id != pkg || t["kind"][0] != "test" || t["name"] != "core_verify" {
            continue;
        }
        if !crate::paths::source(t["src_path"].as_str(), &dir.join("tests/core_verify.rs"))
            || binary.is_some()
        {
            return Err("ADAPTER_IDENTITY");
        }
        let path = PathBuf::from(e["executable"].as_str().ok_or("NO_BINARY")?);
        if crate::paths::relative(&path, &p.target).is_none()
            || !core_engine::source_path(&path)
            || !path.is_file()
        {
            return Err("ADAPTER_PATH");
        }
        binary = Some(path);
    }
    binary.ok_or("NO_BINARY")
}
fn inner(o: &Options, p: &Project, s: &Snapshot, db: &Value) -> Result<Outcome> {
    let store = p
        .target
        .join("core/v1")
        .join(digest(p.root.as_os_str().as_encoded_bytes()))
        .join("counterexamples");
    let input = o.symbol.as_deref().ok_or("NO_SYMBOL")?;
    let saved = if o.command == "replay" {
        Some(load(&store, input)?)
    } else {
        None
    };
    let name = match &saved {
        Some(v) => v["symbol"].as_str().ok_or("INVALID_RECORD")?,
        None => input,
    };
    let mut q = json!({});
    if agent::answer(&mut q, "query", name, db, &Value::Null) != 0 {
        return Err(if q["status"] == "AMBIGUOUS" {
            "AMBIGUOUS"
        } else {
            "NOT_FOUND"
        });
    }
    let sym = &q["result"];
    let id = sym["id"].as_str().ok_or("NO_SYMBOL")?;
    if sym["evidence"] != "verified" {
        return Err("NO_INDEPENDENT_PROOF");
    }
    let source: Vec<String> =
        serde_json::from_value(sym["declared"]["pending_l2"].clone()).map_err(|_| "NO_ENSURES")?;
    if source.is_empty() {
        return Err("NO_ENSURES");
    }
    let lib = id.split("::").next().ok_or("NO_UNIT")?;
    let (pkg, package, dir) = p.adapters.get(lib).ok_or("NO_ADAPTER")?;
    let tests: Vec<_> = s
        .sources
        .iter()
        .filter_map(|(path, hash)| {
            path.strip_prefix(dir.join("tests"))
                .ok()
                .map(|rel| (rel, hash))
        })
        .collect();
    let identity = digest(
        json!([
            id,
            sym["interface"],
            sym["entry"],
            package,
            tests,
            p.features[pkg],
            s.binding["lock"],
            o.selection()
        ])
        .to_string(),
    );
    let invariant = o.invariant || saved.as_ref().is_some_and(|r| r["schema"] == "core.ce.v2");
    if invariant && !o.agent_v3 {
        return Err("REPLAY_BINDING_CHANGED");
    }
    let identity = if let Some(binding) = p.bindings.get(id) {
        if invariant != (binding["mode"] == "invariant") {
            return Err(if saved.is_some() {
                "REPLAY_BINDING_CHANGED"
            } else {
                "L2_BINDING_MODE"
            });
        }
        digest(json!(["core.l2.binding.v1", identity, binding]).to_string())
    } else {
        identity
    };
    let identity = if invariant {
        digest(
            json!([
                "invariant",
                identity,
                source,
                s.binding["manifests"],
                s.binding["graph"]
            ])
            .to_string(),
        )
    } else {
        identity
    };
    if saved.as_ref().is_some_and(|v| v["identity"] != identity) {
        return Err("REPLAY_BINDING_CHANGED");
    }
    let seed = o
        .seed
        .or_else(|| saved.as_ref()?.get("seed")?.as_u64())
        .ok_or("NO_SEED")?;
    let binary = compile(p, o, s, lib)?;
    let allowed = db["symbols"]
        .as_object()
        .ok_or("NO_PROOFS")?
        .iter()
        .filter(|(_, v)| v["evidence"] == "verified" && !v["entry"].is_null())
        .map(|(k, _)| k.clone())
        .collect();
    let result = core_verify::execute(
        &Request {
            binary: &binary,
            cwd: dir,
            subject: id,
            snapshot: &s.id,
            identity: &identity,
            source: &source,
            seed,
            replay: saved.as_ref(),
        },
        o.deadline,
        invariant,
        o.agent_v3.then_some(&allowed),
    )?;
    let mut data = result.details;
    data["status"] = json!(result.status);
    if !sym["entry"].is_null() {
        data["entry"] = sym["entry"].clone();
    }
    if let Some(record) = result.record.filter(|_| o.preview_target.is_none()) {
        let ce = save(&store, &record)?;
        data["ce_id"] = json!(ce);
        // Keep v0.6 replay commands bound to their explicit rule and schema,
        // even when the default matches.
        let selection = match (o.rules, o.agent_v3) {
            (core_engine::Rules::V10, true) => " --rules v1.0 --schema core.agent.v3",
            (core_engine::Rules::V10, false) => " --rules v1.0",
            (core_engine::Rules::V08, true) => " --rules v0.8 --schema core.agent.v3",
            (core_engine::Rules::V08, false) => " --rules v0.8",
            (core_engine::Rules::V06, true) => " --rules v0.6 --schema core.agent.v3",
            (core_engine::Rules::V06, false) => " --rules v0.6",
            _ => "",
        };
        data["command"] = json!(format!("cargo core replay {ce}{selection} --json"));
    } else if saved.is_some() {
        data["ce_id"] = json!(input);
    }
    Ok(Outcome {
        code: if result.status == "BOUNDED_PASS" {
            0
        } else {
            1
        },
        status: result.status,
        data,
    })
}
pub fn evaluate(o: &Options, p: &Project, s: &Snapshot, db: &Value) -> Outcome {
    inner(o, p, s, db).unwrap_or_else(|why| {
        let (code, status) = match why {
            "EVIDENCE_IO" | "ADAPTER_BUILD_IO" | "ADAPTER_START" | "NATIVE_CHANNEL" => (3, "ERROR"),
            "ADAPTER_BUILD_FAILED" => (1, "REJECT"),
            "NO_INDEPENDENT_PROOF" if o.agent_v3 => (2, "NOT_RUN"),
            _ => (2, "UNKNOWN"),
        };
        Outcome {
            code,
            status,
            data: json!({"status":status,"reason":why,"snapshot":s.id}),
        }
    })
}
