//! Compare committed Git objects using two independent strict L1 analyses.
mod compare;
mod git;
mod side;
use crate::{
    options::Options,
    Error::{self, Blocked, Fault},
    Result,
};
use serde_json::{json, Value};
use side::Copy;
use std::{
    collections::BTreeSet,
    env,
    path::{Path, PathBuf},
    process::ExitCode,
};

fn manifest(root: &Path, o: &Options) -> Result<PathBuf> {
    let cwd = env::current_dir()
        .and_then(|p| p.canonicalize())
        .map_err(|_| Fault("CWD"))?;
    let mut rel = crate::paths::relative(&cwd, root)
        .ok_or(Blocked("OUTSIDE_REPOSITORY"))?
        .to_owned();
    let arg = Path::new(o.manifest.as_deref().unwrap_or("Cargo.toml"));
    let path = if arg.is_absolute() {
        rel.clear();
        crate::paths::relative(arg, root).ok_or(Blocked("OUTSIDE_REPOSITORY"))?
    } else {
        arg
    };
    for c in path.components() {
        use std::path::Component;
        match c {
            Component::CurDir => (),
            Component::Normal(name) => rel.push(name),
            Component::ParentDir if rel.pop() => (),
            _ => return Err(Blocked("OUTSIDE_REPOSITORY")),
        }
    }
    if rel.file_name().is_none_or(|v| v != "Cargo.toml") {
        return Err(Blocked("MANIFEST_PATH"));
    }
    Ok(rel)
}
fn execute(o: &Options, doc: &mut Value) -> Result<u8> {
    let root = git::root()?;
    let manifest = manifest(&root, o)?;
    let base = git::resolve(o.base.as_deref().ok_or(Fault("BASE"))?);
    let head = git::resolve(o.head.as_deref().unwrap_or("HEAD"));
    doc["base"]["commit"] = json!(base.as_ref().ok());
    doc["head"]["commit"] = json!(head.as_ref().ok());
    let (base, head) = (base?, head?);
    if env::var_os("CARGO_HOME")
        .map(PathBuf::from)
        .or_else(|| env::var_os("HOME").map(|h| PathBuf::from(h).join(".cargo")))
        .is_some_and(|dir| {
            !dir.is_absolute()
                || crate::paths::inside(&dir, &root)
                || dir
                    .canonicalize()
                    .is_ok_and(|c| crate::paths::inside(&c, &root))
        })
    {
        return Err(Blocked("WORKSPACE_CARGO_HOME"));
    }
    let policy = side::policy(&root)?;
    let tmp = git::Scratch::create(&root)?;
    let export = |side: &str, commit: String| -> Result<Copy> {
        let path = tmp.0.join(side).join("repo");
        git::export(&path, &commit)?;
        Ok(Copy {
            root: path,
            original: root.clone(),
            manifest: manifest.clone(),
            commit,
        })
    };
    let a = export("base", base)?;
    let b = export("head", head)?;
    doc["stage"] = json!("base");
    let first = a.analyze(o)?;
    doc["base"] = first.meta.clone();
    doc["stage"] = json!("head");
    let second = b.analyze(o)?;
    doc["head"] = second.meta.clone();
    doc["stage"] = json!("validation");
    a.validate(o, &first)?;
    b.validate(o, &second)?;
    if side::policy(&root)? != policy {
        return Err(Blocked("POLICY_CHANGED"));
    }
    for field in ["config", "tools"] {
        if first.meta[field] != second.meta[field] {
            return Err(Blocked("CONFIG_MISMATCH"));
        }
    }
    let (rc, data) = compare::compare(&first, &second);
    *doc = data;
    Ok(rc)
}
const STATUS: [&str; 4] = ["NO_REGRESSION", "REGRESSION", "INCOMPARABLE", "ERROR"];
fn output(mut doc: Value, rc: u8, json: bool, pr: bool, rules: core_engine::Rules) -> ExitCode {
    doc["status"] = json!(STATUS[rc as usize]);
    doc["schema"] = json!("core.diff.v1");
    doc["command"] = json!("diff");
    doc["rules"] = json!(rules.name());
    doc["exit_code"] = json!(rc);
    doc["includes_uncommitted"] = json!(false);
    if json {
        println!("{doc}");
    } else if pr {
        public_summary(&doc);
    } else {
        terminal(&doc);
    }
    ExitCode::from(rc)
}

fn symbol(row: &Value) -> &str {
    row["symbol"].as_str().unwrap_or("—")
}
fn strings(v: &Value) -> String {
    v.as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect::<Vec<_>>()
        .join(", ")
}
fn terminal(doc: &Value) {
    println!(
        "Core S | {} | {} | committed files only (uncommitted changes excluded)",
        doc["status"].as_str().unwrap_or("ERROR"),
        doc["rules"].as_str().unwrap_or("unknown")
    );
    for side in ["base", "head"] {
        let r = &doc[side];
        println!(
            "{side}  {}  snapshot {}",
            r["commit"].as_str().unwrap_or("unavailable"),
            r["snapshot"].as_str().unwrap_or("unavailable")
        );
    }
    println!("L2 declarations only. No behavioral tests executed.");
    for row in doc["records"].as_array().into_iter().flatten() {
        let (a, b) = (&row["before"], &row["after"]);
        println!(
            "{} → {}  [{} → {}]",
            symbol(a),
            symbol(b),
            a["evidence"].as_str().unwrap_or("—"),
            b["evidence"].as_str().unwrap_or("—")
        );
        for key in ["regressions", "additions", "review"] {
            let list = strings(&row[key]);
            if !list.is_empty() {
                println!("  {key}  {list}");
            }
        }
        for caller in row["impact"].as_array().into_iter().flatten() {
            for side in ["base", "head"] {
                if !caller[side].is_null() {
                    println!("  {side}  {}", strings(&caller[side]).replace(", ", " → "));
                }
            }
        }
    }
    let reasons = strings(&doc["incomplete"]);
    if !reasons.is_empty() {
        println!("Incomplete  {reasons}");
    }
}

// No paths, hashes, warnings, hidden totals, original ordering or inferred grants.
// Unless an operator supplies an external allowlist, emit only the verdict.
fn public_summary(doc: &Value) {
    let allowed = env::var_os("CORE_PUBLIC_POLICY")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .and_then(|p| p.canonicalize().ok())
        .filter(|p| git::root().is_ok_and(|r| !crate::paths::inside(p, &r)))
        .and_then(|p| std::fs::read(p).ok())
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok());
    let mut lines = BTreeSet::new();
    for r in doc["records"].as_array().into_iter().flatten() {
        let s = if r["before"].is_null() {
            &r["after"]
        } else {
            &r["before"]
        };
        if s["public"] != true
            || !allowed.as_ref().is_some_and(|a| {
                a["symbols"]
                    .as_array()
                    .is_some_and(|xs| xs.contains(&s["symbol"]))
            })
        {
            continue;
        }
        for key in ["regressions", "additions", "review"] {
            let list = strings(&r[key]);
            if !list.is_empty() {
                lines.insert(format!("- {} · {key} · {list}", symbol(s)));
            }
        }
    }
    println!(
        "### Core S · {}\n\nCommitted revisions only · strict L1 · L2 not run · filtered view",
        doc["status"].as_str().unwrap_or("ERROR")
    );
    for line in lines {
        println!("{line}");
    }
}
pub(super) fn run(o: Options) -> ExitCode {
    let mut doc =
        json!({"base":{},"head":{},"records":[],"graph_complete":false,"stage":"resolve"});
    let rc = execute(&o, &mut doc).unwrap_or_else(|e: Error| {
        let (rc, why) = match e {
            Blocked(code) => (2, code),
            Fault(code) => (3, code),
        };
        doc["incomplete"] = json!([why]);
        rc
    });
    output(doc, rc, o.json, o.pr, o.rules)
}
pub(super) fn invalid(args: &[String]) -> ExitCode {
    let mut selected = args.windows(2).filter(|p| p[0] == "--rules");
    let rules = match (selected.next(), selected.next()) {
        (Some(pair), None) => core_engine::Rules::parse(&pair[1])
            .filter(|r| r.supports_v5())
            .unwrap_or_default(),
        _ => core_engine::Rules::default(),
    };
    output(
        json!({"incomplete":["DIFF_ARGUMENT"],"records":[],"graph_complete":false}),
        3,
        args.iter().any(|s| s == "--json"),
        false,
        rules,
    )
}

#[cfg(test)]
mod tests;
