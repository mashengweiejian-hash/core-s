use super::{
    project::{features, Project},
    Error::{Blocked, Fault},
    Result,
};
use crate::options::Options;
use core_engine::Report;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    path::Path,
    process::{Command, Output},
};

use crate::native::Channel;
fn cargo(args: &[&str], o: &Options, channel: Option<&Channel>) -> Result<Output> {
    let mut cmd = if let Some(tools) = o.tools() {
        Command::new(&tools.cargo)
    } else {
        Command::new(std::env::var_os("CARGO").unwrap_or_else(|| "cargo".into()))
    };
    if o.command == "diff" {
        cmd.env(
            "CARGO_TARGET_DIR",
            o.preview_target.as_ref().ok_or(Fault("DIFF_TARGET"))?,
        );
    }
    cmd.args(args).arg("--frozen");
    if let Some(t) = o.bare().filter(|_| args[0] == "metadata") {
        cmd.args(["--filter-platform", t]);
    }
    if let Some(wrapper) = channel {
        wrapper.configure(&mut cmd);
    }
    if let Some(tools) = o.tools() {
        cmd.env("RUSTC", &tools.compiler);
        #[cfg(windows)]
        if channel.is_some() {
            cmd.env("CORE_S_WRAPPER_DRIVER", &tools.compiler);
        }
    }
    if o.lib && args[0] == "metadata" {
        let package = o.package.as_deref().ok_or(Blocked("PACKAGE_SELECTION"))?;
        let mut args = o.features.iter();
        while let Some(a) = args.next() {
            cmd.arg(a);
            if a == "--features" {
                let flags = args.next().ok_or(Blocked("BAD_FEATURE"))?;
                cmd.arg(
                    flags
                        .split([',', ' '])
                        .filter(|f| !f.is_empty())
                        .map(|f| format!("{package}/{f}"))
                        .collect::<Vec<_>>()
                        .join(","),
                );
            }
        }
    } else {
        cmd.args(&o.features);
    }
    if args[0] == "check" {
        if let Some(t) = &o.preview_target {
            cmd.arg("--target-dir").arg(t);
        }
        if let Some(name) = &o.package {
            cmd.arg("-p").arg(name);
        } else {
            cmd.arg("--workspace");
        }
        if o.release {
            cmd.arg("--release");
        }
        if let Some(t) = &o.target {
            cmd.arg("--target").arg(t);
        }
    }
    if let Some(path) = &o.manifest {
        cmd.arg("--manifest-path").arg(path);
    }
    #[cfg(debug_assertions)]
    if args[0] == "check"
        && std::env::args_os().nth(1).as_deref() == Some("__session_check".as_ref())
    {
        if let Some(path) =
            std::env::var_os("CORE_SESSION_TEST_BARRIER").map(std::path::PathBuf::from)
        {
            if path.is_absolute()
                && std::fs::read_to_string(path.join("arm")).as_deref().ok() == Some("compile")
            {
                use std::process::Stdio;
                let child = cmd
                    .stdin(Stdio::null())
                    .stdout(Stdio::piped())
                    .stderr(Stdio::piped())
                    .spawn()
                    .map_err(|_| Fault("CARGO_START"))?;
                let mut record = std::fs::File::create_new(path.join("cargo-pid"))
                    .map_err(|_| Fault("CARGO_START"))?;
                std::io::Write::write_all(&mut record, child.id().to_string().as_bytes())
                    .map_err(|_| Fault("CARGO_START"))?;
                drop(record);
                crate::serve::barrier("compile", None);
                return child.wait_with_output().map_err(|_| Fault("CARGO_START"));
            }
        }
    }
    crate::timed::output(cmd, o).map_err(|_| Fault("CARGO_START"))
}
pub fn metadata(o: &Options) -> Result<Project> {
    Project::load(&metadata_json(o)?, o)
}
pub(crate) fn metadata_json(o: &Options) -> Result<Value> {
    crate::bare::preflight(o)?;
    if o.agent_v3 {
        crate::governance::preflight()?;
    }
    let output = cargo(&["metadata", "--format-version=1"], o, None)?;
    if !output.status.success() {
        return Err(Fault("CARGO_METADATA_OR_LOCK"));
    }
    let m: Value = serde_json::from_slice(&output.stdout).map_err(|_| Fault("BAD_METADATA"))?;
    Ok(m)
}
fn span(root: &Path, s: &Value) -> Value {
    let file = Path::new(s["file_name"].as_str().unwrap_or(""));
    let name = if file.is_absolute() {
        file.strip_prefix(root).unwrap_or(Path::new("<external>"))
    } else {
        file
    };
    json!({"file":name.to_string_lossy(),"start":s["byte_start"].as_u64().unwrap_or(0),"end":s["byte_end"].as_u64().unwrap_or(0)})
}
fn diagnostic(p: &Project, event: &Value, r: &mut Report) -> bool {
    let m = &event["message"];
    let is_error = m["level"] == "error";
    if !is_error && m["level"] != "warning" {
        return false;
    }
    let code = m["code"]["code"].as_str().unwrap_or("RUSTC");
    let ambiguous = matches!(code, "E0659" | "E0034" | "E0252" | "E0255" | "E0254");
    let spans = m["spans"].as_array().map(Vec::as_slice).unwrap_or_default();
    let main = spans.iter().position(|s| s["is_primary"] == true);
    let mut secondary: Vec<Value> = spans
        .iter()
        .enumerate()
        .filter(|(i, _)| Some(*i) != main)
        .map(|(_, s)| span(&p.root, s))
        .collect();
    for child in m["children"].as_array().into_iter().flatten() {
        for s in child["spans"].as_array().into_iter().flatten() {
            secondary.push(span(&p.root, s));
        }
    }
    r.diagnostics.push(json!({
        "source":"rustc","code":code,"level":"build","symbol":event["target"]["name"].as_str().unwrap_or(""),
        "span":span(&p.root,main.map(|i|&spans[i]).unwrap_or(&Value::Null)),
        "secondary":secondary,"path":[],"message":m["message"].as_str().unwrap_or("rustc diagnostic"),
        "reason":if ambiguous{"AMBIGUOUS_BINDING"}else{"COMPILER"},
        "severity":if !is_error{"warning"}else if ambiguous{"unknown"}else{"error"},
        "evidence":"compiler"
    }));
    is_error
}

// Cargo stderr may contain source fragments, paths or environment data.
// Only return fixed reason codes to the JSON client.
fn check_failure(stderr: &[u8]) -> &'static str {
    let message = String::from_utf8_lossy(stderr);
    if message.contains("unknown program") || message.contains("applet not found") {
        "CARGO_WRAPPER_DISPATCH"
    } else if message.contains("could not execute process") || message.contains("never executed") {
        "CARGO_PROCESS_START"
    } else if message.contains("--frozen") || message.contains("offline mode") {
        "CARGO_FROZEN"
    } else {
        "CARGO_CHECK"
    }
}

pub fn check(p: &Project, o: &Options, id: &str, r: &mut Report) -> Result<bool> {
    observed(p, o, id, r, &mut Counts::default())
}

#[derive(Default)]
pub(crate) struct Counts {
    pub deps: usize,
    pub fresh: usize,
    pub business: usize,
}

pub(crate) fn observed(
    p: &Project,
    o: &Options,
    id: &str,
    r: &mut Report,
    counts: &mut Counts,
) -> Result<bool> {
    crate::bare::preflight(o)?;
    let channel = Channel::open(&p.target, id)?;
    let out = cargo(
        &["check", "--lib", "--message-format=json"],
        o,
        Some(&channel),
    )?;
    let mut roles = BTreeSet::new();
    let mut built = BTreeSet::new();
    let mut compiler_error = false;
    let mut mismatch = false;
    for row in out.stdout.split(|&b| b == b'\n').filter(|l| !l.is_empty()) {
        let event: Value = serde_json::from_slice(row).map_err(|_| Fault("CARGO_PROTOCOL"))?;
        match event["reason"].as_str() {
            Some("compiler-message") => compiler_error |= diagnostic(p, &event, r),
            Some("compiler-artifact") => {
                if let Some(t) = o.bare() {
                    crate::bare::artifact(p, t, &event, &mut roles)?;
                }
                let id = event["package_id"].as_str().ok_or(Fault("BAD_ARTIFACT"))?;
                let fresh = event["fresh"] == true;
                if p.materials.contains_key(id) {
                    counts.deps += 1;
                    counts.fresh += usize::from(fresh);
                }
                let Some(u) = p.units.get(id) else {
                    continue;
                };
                if o.rules.supports_v4() && o.preview_target.is_some() && fresh {
                    return Err(Blocked("PREVIEW_BUSINESS_REUSE"));
                }
                counts.business += 1;
                let target = &event["target"];
                if target["name"] != u.name
                    || target["kind"][0] != "lib"
                    || !crate::paths::source(target["src_path"].as_str(), &u.src)
                    || features(&event["features"])? != p.features[id]
                {
                    mismatch = true;
                }
                built.insert(id.to_owned());
            }
            Some("build-script-executed" | "build-finished") => {}
            _ => return Err(Fault("CARGO_PROTOCOL")),
        }
    }
    if compiler_error {
        return Ok(false);
    }
    if !out.status.success() {
        return Err(Fault(check_failure(&out.stderr)));
    }
    if o.bare().is_some() {
        crate::bare::complete(p, &roles)?;
    }
    if mismatch || built.len() != p.units.len() {
        return Err(Blocked("ARTIFACT_MISMATCH"));
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::check_failure;
    #[test]
    fn cargo_errors_only_expose_fixed_categories() {
        assert_eq!(
            check_failure(b"coreutils: unknown program 'private_name'"),
            "CARGO_WRAPPER_DISPATCH"
        );
        assert_eq!(
            check_failure(b"could not execute process foo"),
            "CARGO_PROCESS_START"
        );
        assert_eq!(
            check_failure(b"missing dependency in offline mode"),
            "CARGO_FROZEN"
        );
        assert_eq!(check_failure(b"private detail"), "CARGO_CHECK");
    }
}
