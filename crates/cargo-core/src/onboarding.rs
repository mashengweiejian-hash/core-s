//! Static first contact. Do not call metadata, rustc, the proof session or
//! package-controlled programs here, even when an SDK appears to match.
mod manifest;
mod transaction;

use crate::{options::Options, Error, Error::Blocked, Result};
use manifest::Plan;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    process::ExitCode,
};

fn reason(err: Error) -> &'static str {
    match err {
        Error::Blocked(s) | Error::Fault(s) => s,
    }
}

fn channel(label: &str) -> Option<&str> {
    (!label.is_empty()
        && label.len() <= 96
        && label
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '-'))
    .then_some(label)
}

fn inspect(plan: &Plan, rules: core_engine::Rules) -> Result<Value> {
    let doc = &plan.doc;
    let name = doc["package"]["name"]
        .as_str()
        .ok_or(Blocked("SELECT_PACKAGE_MANIFEST"))?;
    let lib = &doc["lib"];
    let unit = lib["name"].as_str().unwrap_or(name).replace('-', "_");
    if unit.is_empty() || !unit.chars().all(|c| c.is_alphanumeric() || c == '_') {
        return Err(Blocked("PACKAGE_NAME"));
    }
    let edition = plan.field("edition").as_str().unwrap_or("2015");
    let mut blockers = BTreeSet::<String>::new();
    if !matches!(edition, "2021" | "2024") {
        blockers.insert("UNSUPPORTED_EDITION".into());
    }
    let build = &doc["package"]["build"];
    let build_script = build != false
        && (build.is_string() || build == true || plan.dir.join("build.rs").exists());
    let proc_macro = lib["proc-macro"] == true || lib["proc_macro"] == true;
    if build_script || proc_macro {
        blockers.insert("UNAPPROVED_BUILD".into());
    }
    let bin = doc["bin"].is_array()
        || doc["package"]["autobins"] != false
            && (plan.dir.join("src/main.rs").exists() || plan.dir.join("src/bin").is_dir());
    if bin {
        blockers.insert("UNSUPPORTED_BUILD_TARGET".into());
    }
    for directory in plan.dir.ancestors() {
        if ["config", "config.toml"]
            .iter()
            .any(|f| directory.join(".cargo").join(f).exists())
        {
            blockers.insert("UNVERIFIED_COMPILER_CONFIG".into());
        }
    }
    if let Err(e) = crate::governance::preflight() {
        blockers.insert(reason(e).into());
    }
    let locked = core_engine::source_path(&plan.workspace.join("Cargo.lock"))
        && plan.workspace.join("Cargo.lock").is_file();
    if !locked {
        blockers.insert("UNFROZEN_WORKSPACE".into());
    }
    let mut deps = BTreeMap::new();
    let mut review = BTreeSet::new();
    let mut executable_deps = BTreeSet::new();
    for section in ["dependencies", "build-dependencies", "dev-dependencies"] {
        if let Some(declared) = doc[section].as_object() {
            for (alias, config) in declared {
                if alias == "core-contracts" {
                    continue;
                }
                let package = config["package"].as_str().unwrap_or(alias);
                review.insert(package);
                if let Some(local) = config["path"].as_str() {
                    if let Ok(file) =
                        manifest::local_file(&plan.dir, &format!("{local}/Cargo.toml"))
                    {
                        if let Ok(pkg) = Plan::load(&file) {
                            let b = &pkg.doc["package"]["build"];
                            if pkg.doc["lib"]["proc-macro"] == true
                                || pkg.doc["lib"]["proc_macro"] == true
                                || (b != false
                                    && (b.is_string()
                                        || b == true
                                        || pkg.dir.join("build.rs").exists()))
                            {
                                executable_deps.insert(package);
                                blockers.insert("UNAPPROVED_BUILD".into());
                            }
                        }
                    }
                }
                if section == "dependencies" {
                    deps.insert(alias.replace('-', "_"), format!("@{package}"));
                }
            }
        }
    }
    if !review.is_empty() || doc["target"].is_object() {
        blockers.insert("DEPENDENCY_GRAPH_UNRESOLVED".into());
    }
    let mut features = BTreeSet::new();
    if let Some(table) = doc["features"].as_object() {
        let mut todo = if table.contains_key("default") {
            vec!["default"]
        } else {
            vec![]
        };
        while let Some(key) = todo.pop() {
            if !features.insert(key.to_owned()) {
                continue;
            }
            if let Some(xs) = table.get(key).and_then(Value::as_array) {
                todo.extend(xs.iter().filter_map(Value::as_str));
            }
        }
    }
    let path = lib["path"].as_str().unwrap_or("src/lib.rs");
    let survey = match manifest::local_file(&plan.dir, path) {
        Ok(src) => core_engine::survey_library_with_rules(
            &plan.dir,
            core_engine::Unit {
                name: unit.clone(),
                src,
                deps,
                features,
                contract_macro: true,
            },
            rules,
        ),
        Err(e) => {
            blockers.insert(reason(e).to_owned());
            json!({"entries":[],"issues":[],"indexed_files":0})
        }
    };
    for r in survey["issues"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
    {
        blockers.insert(r.to_owned());
    }
    let entries = survey["entries"].as_array().unwrap();
    let roots: Vec<_> = entries.iter().filter(|e| e["annotated"] == true).collect();
    for r in &roots {
        if let Some(reason) = r["obstacle"].as_str() {
            blockers.insert(reason.into());
        }
    }
    if roots.is_empty() {
        blockers.insert("NO_ROOTS".into());
    }
    let candidates: Vec<_> = entries
        .iter()
        .filter(|e| e["annotated"] == false && e["obstacle"].is_null())
        .collect();
    let recommendation = candidates.first().map(|e| {
        json!({"symbol":e["symbol"],"file":e["file"],"line":e["line"],
        "annotation":"#[core_contracts::contract(no_alloc, no_panic)]"})
    });
    let pinned = plan.dir.ancestors().find_map(|d| {
        ["rust-toolchain.toml", "rust-toolchain"]
            .iter()
            .find_map(|name| {
                let p = d.join(name);
                if !p.exists() {
                    return None;
                }
                let text = manifest::read(&p).ok()?;
                let doc = toml::from_str::<Value>(&text).ok();
                let label = doc
                    .as_ref()
                    .and_then(|v| v["toolchain"]["channel"].as_str())
                    .unwrap_or(text.trim());
                Some(channel(label).unwrap_or("custom").to_owned())
            })
    });
    let policy = crate::governance::policy_state(&plan.workspace);
    if let Err(e) = &policy {
        blockers.insert(e.to_string());
    }
    Ok(
        json!({"package":name,"edition":edition,"target":{"library":unit,"source":path,"binary":bin},
        "toolchain":{"os":std::env::consts::OS,"arch":std::env::consts::ARCH,
        "selection":std::env::var("RUSTUP_TOOLCHAIN").ok().as_deref().and_then(channel),"pinned":pinned,
        "rust_version":plan.field("rust-version"),"probed":false},
        "lockfile":locked,"build":{"build_script":build_script,"proc_macro":proc_macro,
            "policy":policy.unwrap_or("invalid"),"approval":"not_evaluated","dependencies_to_review":review,"executable_dependencies":executable_deps},
        "inventory":survey,"annotated":roots.len(),"candidates":candidates.len(),"recommendation":recommendation,
        "blockers":blockers}),
    )
}

fn action(o: &Options) -> Result<Value> {
    let path = manifest::path(o)?;
    let plan = Plan::load(&path)?;
    if !plan.doc["package"].is_object() {
        let members = &plan.doc["workspace"]["members"];
        if !members.is_array() {
            return Err(Blocked("PACKAGE_REQUIRED"));
        }
        if o.command == "init" {
            return Err(Blocked("SELECT_PACKAGE_MANIFEST"));
        }
        let mut packages = vec![];
        for m in members.as_array().unwrap() {
            let rel = m.as_str().ok_or(Blocked("INVALID_MEMBER"))?;
            let sub = manifest::local_file(&plan.dir, &format!("{rel}/Cargo.toml"));
            let info = sub
                .and_then(|path| Plan::load(&path))
                .and_then(|p| describe(&p, o));
            packages.push(info.unwrap_or_else(|e| json!({"blockers":[reason(e)]})));
        }
        return Ok(
            json!({"status":"INSPECTED","members":packages,"scope":"explicit members","blockers":["SELECT_PACKAGE_MANIFEST"]}),
        );
    }
    let mut info = describe(&plan, o)?;
    if o.command == "init" {
        if let Some(r) = info["sdk"]["error"].as_str() {
            info["blockers"] = json!([r]);
            info["status"] = json!("BLOCKED");
        } else if o.apply {
            let patch = info["patch"].as_str().unwrap();
            if o.expect.as_ref().is_some_and(|s| info["plan_sha256"] != *s) {
                return Err(Blocked("STALE_PLAN"));
            }
            if !patch.is_empty() {
                transaction::commit(&path, &plan.original, patch, || {
                    if plan.workspace != plan.dir
                        && core_engine::digest(manifest::read(&plan.workspace.join("Cargo.toml"))?)
                            != plan.workspace_hash
                    {
                        return Err(Blocked("WORKSPACE_CHANGED"));
                    }
                    if plan.dependency(o.sdk.as_deref())?.1 != patch {
                        return Err(Blocked("SDK_CHANGED"));
                    }
                    Ok(())
                })?;
                info["status"] = json!("APPLIED");
                info["sdk"]["configured"] = json!(true);
                info["blockers"]
                    .as_array_mut()
                    .unwrap()
                    .retain(|x| x != "SDK_NOT_CONFIGURED");
                info["lockfile_recheck_required"] = json!(true);
            } else {
                info["status"] = json!("UNCHANGED");
            }
        }
    }
    Ok(info)
}

fn describe(plan: &Plan, o: &Options) -> Result<Value> {
    let mut info = inspect(plan, o.rules)?;
    let init = o.command == "init";
    info["status"] = json!(if init { "PREVIEW" } else { "INSPECTED" });
    match plan.dependency(o.sdk.as_deref()) {
        Ok((v, patch)) => {
            info["sdk"] = json!({"version":v,"configured":patch.is_empty(),"identity":"reviewed_source_pair"});
            if !patch.is_empty() {
                info["blockers"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!("SDK_NOT_CONFIGURED"));
            }
            if init {
                let mut identity = json!([
                    plan.dir,
                    plan.workspace_hash,
                    core_engine::digest(&plan.original),
                    patch
                ]);
                // Keep released v0.5 plan IDs byte-compatible. New plans are rule-bound.
                if o.rules != core_engine::Rules::V05 {
                    identity = json!([o.rules.name(), identity]);
                }
                info["plan_sha256"] = json!(core_engine::digest(identity.to_string()));
                info["patch"] = json!(patch);
            }
        }
        Err(e) => {
            let issue = reason(e);
            info["sdk"] = json!({"error":issue});
            info["blockers"].as_array_mut().unwrap().push(json!(issue));
        }
    }
    Ok(info)
}

fn display(info: &Value) {
    println!(
        "{}  {}  (static inventory only, 0 certified)",
        info["package"], info["status"]
    );
    if info["target"].is_object() {
        println!(
            "Host {} / target {} / SDK {} / lockfile {}",
            info["toolchain"], info["target"], info["sdk"], info["lockfile"]
        );
        println!(
            "Build {} / annotated {} / possible entries {}",
            info["build"], info["annotated"], info["candidates"]
        );
        for row in info["inventory"]["entries"].as_array().unwrap() {
            println!(
                "  {} {} {}",
                if row["annotated"] == true {
                    "root"
                } else if row["obstacle"].is_null() {
                    "try"
                } else {
                    "blocked"
                },
                row["symbol"],
                row["obstacle"].as_str().unwrap_or("")
            );
        }
    }
    if let Some(members) = info["members"].as_array() {
        for m in members {
            display(m);
        }
    }
    println!("Findings {}", info["blockers"]);
    if matches!(
        info["sdk"]["error"].as_str(),
        Some("SDK_NOT_FOUND" | "SDK_DIFFERENT_VOLUME")
    ) {
        println!("Pass --sdk pointing to the reviewed core-contracts directory next to core-spec on the project volume.");
    }
    if info["status"] == "APPLIED" {
        println!("Review the contract, then prepare Cargo.lock before strict check.");
    }
    if let Some(patch) = info["patch"].as_str() {
        println!("Cargo.toml append (plan {})\n{patch}", info["plan_sha256"]);
    }
    let r = &info["recommendation"];
    if r.is_object() {
        println!(
            "Consider {} above {} at {}:{}",
            r["annotation"].as_str().unwrap(),
            r["symbol"],
            r["file"],
            r["line"]
        );
    }
}

pub(super) fn run(o: &Options) -> ExitCode {
    let mut info = action(o).unwrap_or_else(|e| json!({"status":"BLOCKED","blockers":[reason(e)]}));
    let code = if info["status"] == "BLOCKED" { 2 } else { 0 };
    info["schema"] = json!("core.agent.v3");
    info["command"] = json!(o.command);
    info["rules"] = json!(o.rules.name());
    info["certified"] = json!(0);
    info["executed"] = json!(false);
    info["exit_code"] = json!(code);
    if o.json {
        println!("{info}");
    } else {
        display(&info);
    }
    ExitCode::from(code)
}
