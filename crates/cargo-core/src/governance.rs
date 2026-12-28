//! Local execution authority is independent of the consumer's declarations.
//! The invoking account, its toolchain, and its Cargo home are trusted, never
//! a manifest, a repository-local Cargo configuration, or an SDK namesake.
mod boundary;
mod guards;
use crate::{options::Options, preview::pool, Error::Blocked, Result};
use core_engine::digest;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};
const REG: &str = "registry+https://github.com/rust-lang/crates.io-index";

pub struct Policy {
    pub external: BTreeSet<String>,
    pub contracts: BTreeMap<String, Value>,
    fingerprint: String,
    host: String,
    valid_until: u64,
    guards: Vec<guards::Proposal>,
    pub display_pin: Value,
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or(Blocked("INVALID_POLICY_FIELD"))
}
fn list<'a>(v: &'a Value, key: &str) -> Result<&'a [Value]> {
    v[key]
        .as_array()
        .map(Vec::as_slice)
        .ok_or(Blocked("INVALID_POLICY_LIST"))
}
fn time() -> Result<u64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|v| v.as_secs())
        .ok()
        .filter(|t| *t >= 1_700_000_000)
        .ok_or(Blocked("INVALID_CLOCK"))
}
pub fn preflight() -> Result<()> {
    let bad = Blocked("UNVERIFIED_COMPILER_CONFIG");
    for (k, v) in env::vars_os() {
        let key = k.to_string_lossy().to_ascii_uppercase();
        if key == "RUSTFLAGS" && v == "-Lnative=." {
            continue;
        }
        if !v.is_empty()
            && (matches!(
                key.as_str(),
                "RUSTC_WRAPPER"
                    | "RUSTC_WORKSPACE_WRAPPER"
                    | "RUSTFLAGS"
                    | "CARGO_ENCODED_RUSTFLAGS"
                    | "RUSTC"
                    | "RUSTC_BOOTSTRAP"
            ) || key.starts_with("CARGO_TARGET_") && key != "CARGO_TARGET_DIR"
                || key.starts_with("CARGO_BUILD_") && key != "CARGO_BUILD_JOBS"
                || key.starts_with("CARGO_ALIAS_"))
        {
            return Err(bad);
        }
    }
    for parent in env::current_dir().map_err(|_| Blocked("CWD"))?.ancestors() {
        for file in ["config", "config.toml"] {
            if !matches!(fs::symlink_metadata(parent.join(".cargo").join(file)),Err(e) if e.kind()==std::io::ErrorKind::NotFound)
            {
                return Err(bad);
            }
        }
    }
    Ok(())
}

// A policy that is withdrawn and then restored is a new display epoch,
// even if both file contents and the last-write timestamp are restored.
fn approval_stamp() -> Option<String> {
    let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })?;
    crate::reuse::file_stamp(&PathBuf::from(home).join(".core-s-policy-v1/approvals.json"))
}

pub(crate) fn policy(root: &Path) -> Result<Value> {
    let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
        .map(PathBuf::from)
        .ok_or(Blocked("POLICY_HOME"))?;
    let dir = home.join(".core-s-policy-v1");
    let bad = || Blocked("UNPROTECTED_POLICY");
    if !dir.is_absolute()
        || crate::paths::inside(&dir, root)
        || crate::paths::inside(root, &dir)
        || !core_engine::source_path(&home)
    {
        return Err(bad());
    }
    if matches!(fs::symlink_metadata(&dir),Err(e) if e.kind()==std::io::ErrorKind::NotFound) {
        return Ok(Value::Null);
    }
    let bytes = pool::sealed_policy(&dir).ok_or_else(bad)?;
    let doc: Value = serde_json::from_slice(&bytes).map_err(|_| bad())?;
    if doc["version"] != 1 || !doc["build"].is_object() || !doc["boundaries"].is_object() {
        return Err(bad());
    }
    Ok(doc)
}

pub(crate) fn tree(dir: &Path) -> Result<String> {
    let mut files = BTreeMap::new();
    if !core_engine::source_path(dir) {
        return Err(Blocked("PACKAGE_PATH"));
    }
    pool::source(dir, dir, &mut files).ok_or(Blocked("PACKAGE_INPUT"))?;
    files.remove(".cargo-checksum.json");
    if files.keys().any(|k| k.contains(['\n', '\r', ':'])) {
        return Err(Blocked("PACKAGE_INPUT"));
    }
    Ok(digest(
        files
            .iter()
            .map(|(k, v)| format!("{k}:{v}\n"))
            .collect::<String>(),
    ))
}
fn executable(p: &Value) -> Result<bool> {
    Ok(list(p, "targets")?
        .iter()
        .any(|t| matches!(t["kind"][0].as_str(), Some("proc-macro" | "custom-build"))))
}
struct External<'a> {
    package: &'a Value,
    src: PathBuf,
    hash: String,
    features: &'a Value,
}
impl Policy {
    pub fn load(m: &Value, o: &Options) -> Result<Self> {
        let root = Path::new(text(m, "workspace_root")?);
        if env::var_os("CARGO_HOME")
            .map(PathBuf::from)
            .is_some_and(|v| {
                v.canonicalize()
                    .is_ok_and(|h| crate::paths::inside(&h, root))
            })
        {
            return Err(Blocked("WORKSPACE_CARGO_HOME"));
        }
        if !core_engine::source_path(root) || !core_engine::source_path(&root.join("Cargo.lock")) {
            return Err(Blocked("UNFROZEN_WORKSPACE"));
        }
        let stamp = o.display_boundaries.then(approval_stamp).flatten();
        let mut local = policy(root)?;
        if o.display_boundaries
            && !local.is_null()
            && (stamp.is_none() || stamp != approval_stamp())
        {
            return Err(Blocked("STALE"));
        }
        if let Some(obj) = local.as_object_mut() {
            obj.remove("advisory");
        }
        let now = time()?;
        let mut end = u64::MAX;
        let members = list(m, "workspace_members")?;
        let nodes = list(&m["resolve"], "nodes")?;
        let mut deps = BTreeMap::new();
        let mut external = BTreeSet::new();
        let mut inputs = BTreeMap::new();
        let mut aliases = BTreeMap::new();
        let mut reviewed = BTreeSet::new();
        for p in list(m, "packages")? {
            let id = text(p, "id")?;
            let name = text(p, "name")?;
            let member = members.contains(&p["id"]);
            if matches!(name, "core-contracts" | "core-spec") {
                if member {
                    return Err(Blocked("SDK_SHADOW"));
                }
                continue; // still checked by Sdk::add/validate
            }
            if member {
                if p["metadata"]["core"]["role"] == "cli" {
                    return Err(Blocked("INCOMPLETE_INVENTORY"));
                }
                if executable(p)? {
                    return Err(Blocked("UNAPPROVED_BUILD"));
                }
                continue;
            }
            let manifest = Path::new(text(p, "manifest_path")?);
            let dir = manifest.parent().ok_or(Blocked("PACKAGE_PATH"))?;
            let hash = tree(dir).map_err(|failure| match failure {
                Blocked("PACKAGE_INPUT") if boundary::redirected_library(m, p, dir) => {
                    Blocked("FFI_LIBRARY")
                }
                other => other,
            })?;
            inputs.insert(id, hash.clone());
            let key = format!("{}-{}", name, text(p, "version")?);
            if crate::trust::registry(p) {
                if !pool::CHAIN.contains(&(key.as_str(), hash.as_str())) {
                    return Err(Blocked("SDK_DEPENDENCY_CHANGED"));
                }
                continue;
            }
            let node = nodes
                .iter()
                .find(|n| n["id"] == id)
                .ok_or(Blocked("MISSING_NODE"))?;
            let exec = executable(p)?;
            let built = &local["build"][&key];
            let family = matches!(
                name,
                "serde"
                    | "serde_derive"
                    | "serde_core"
                    | "serde_json"
                    | "memchr"
                    | "itoa"
                    | "zmij"
                    | "syn"
            );
            if exec || p["source"] == REG && family {
                let expires = built["expires"].as_u64().unwrap_or(0);
                if p["source"] != REG
                    || built["source"] != REG
                    || built["sha256"] != hash
                    || built["features"] != node["features"]
                    || expires <= now
                    || !family
                {
                    return Err(Blocked("UNAPPROVED_BUILD"));
                }
                end = end.min(expires);
                reviewed.insert(id);
            } else if !p["source"].is_null() && p["source"] != REG {
                return Err(Blocked("UNREVIEWED_SOURCE"));
            }
            external.insert(id.to_owned());
            deps.insert(
                id,
                External {
                    package: p,
                    hash,
                    src: dir.join("src/lib.rs"),
                    features: &node["features"],
                },
            );
        }
        for n in nodes {
            let from = text(n, "id")?;
            for edge in list(n, "deps")? {
                let to = text(edge, "pkg")?;
                if members.contains(&n["id"]) && deps.contains_key(to) {
                    let alias = text(edge, "name")?;
                    let owner = list(m, "packages")?
                        .iter()
                        .find(|p| p["id"] == from)
                        .ok_or(Blocked("MISSING_PACKAGE"))?;
                    let lib = list(owner, "targets")?
                        .iter()
                        .find(|t| t["kind"][0] == "lib")
                        .ok_or(Blocked("LIB_REQUIRED"))?;
                    let unit = text(lib, "name")?;
                    if alias == "serde"
                        && (deps[to].package["name"] != "serde"
                            || deps[to].package["source"] != REG)
                    {
                        return Err(Blocked("DERIVE_SHADOW"));
                    }
                    if aliases
                        .insert(format!("{unit}::{alias}"), (from, to))
                        .is_some()
                    {
                        return Err(Blocked("AMBIGUOUS_DEPENDENCY"));
                    }
                } else if reviewed.contains(from)
                    && !reviewed.contains(to)
                    && !list(m, "packages")?
                        .iter()
                        .any(|p| p["id"] == to && crate::trust::registry(p))
                {
                    return Err(Blocked("BUILD_GRAPH_SUBSTITUTION"));
                }
            }
        }
        let mut host = String::new();
        let mut guards = Vec::new();
        let policy_hash = digest(local.to_string());
        let mut contracts = BTreeMap::new();
        if !m["metadata"]["core"]["trusted_boundary"].is_null() {
            let mut ids = BTreeSet::new();
            for row in list(&m["metadata"]["core"], "trusted_boundary")? {
                let id = text(row, "id")?;
                let key = text(row, "binding")?;
                let target = text(row, "target")?;
                let resource = row["kind"] == "guard" && o.rules == core_engine::Rules::V08;
                if !ids.insert(id) || (!resource && !host.is_empty() && host != target) {
                    return Err(Blocked("CONFLICTING_BOUNDARY"));
                }
                if !resource {
                    host = target.to_owned();
                }
                let dep = aliases
                    .get(key)
                    .and_then(|&(from, to)| deps.get(to).map(|d| (from, d)));
                if resource {
                    if row["per_target"] == true {
                        if !crate::bare::supported(target) {
                            return Err(Blocked("BOUNDARY_TARGET"));
                        }
                        if o.bare() != Some(target) {
                            continue;
                        }
                    }
                    let proposal = guards::Proposal::new(row, dep, &local, o, m)?;
                    if let Some(exp) = row["expires"].as_u64().filter(|e| *e > now) {
                        end = end.min(exp)
                    }
                    guards.push(proposal);
                    continue;
                }
                let (call, mut item) = boundary::bind(
                    row,
                    dep.map(|(from, d)| {
                        let unit = key.split_once("::").map_or("", |x| x.0);
                        (
                            o.shadow_owners
                                .get(unit)
                                .map(String::as_str)
                                .unwrap_or(from),
                            d,
                        )
                    }),
                    &local["boundaries"][id],
                    now,
                    &mut end,
                    o,
                )?;
                if o.display_boundaries && local["boundaries"][id]["display"] != true {
                    item["reason"] = json!("BOUNDARY_DISPLAY");
                }
                if contracts.insert(call, item).is_some() {
                    return Err(Blocked("CONFLICTING_BOUNDARY"));
                }
            }
        }
        let fingerprint = digest(json!([local, inputs, contracts]).to_string());
        Ok(Self {
            external,
            contracts,
            fingerprint,
            host,
            valid_until: end,
            guards,
            display_pin: json!({"root":root,"policy":policy_hash,"until":end,"stamp":stamp}),
        })
    }
    pub fn binding(
        &self,
        build: &Value,
        sources: &BTreeMap<PathBuf, String>,
        root: &Path,
    ) -> Result<Value> {
        let tools = &build["tools"];
        if self.valid_until <= time()? {
            return Err(Blocked("STALE"));
        }
        let mut entries = self.contracts.clone();
        if !self.host.is_empty() && tools["host"] != self.host {
            for e in entries.values_mut() {
                e["reason"] = json!("BOUNDARY_TARGET")
            }
        }
        for proposal in &self.guards {
            proposal.bind(build, sources, root, &mut entries)?;
        }
        Ok(json!({"policy":self.fingerprint,"entries":entries}))
    }
}

pub fn current_display(pin: &Value) -> bool {
    let Some(root) = pin["root"].as_str() else {
        return false;
    };
    let Ok(mut local) = policy(Path::new(root)) else {
        return false;
    };
    if let Some(obj) = local.as_object_mut() {
        obj.remove("advisory");
    }
    time().is_ok_and(|t| pin["until"].as_u64().is_some_and(|end| t < end))
        && pin["policy"] == digest(local.to_string())
        && pin["stamp"] == json!(approval_stamp())
}

// The approval is a presentation/exit decision, never a proof input.
// A fresh read after verification binds the complete strict snapshot.
pub fn waiver(root: &Path, doc: &Value, rules: core_engine::Rules) -> Option<Value> {
    let cov = &doc["coverage"];
    if cov["complete"] != true
        || cov["F"] != 0
        || doc["strict_exit_code"] != 2
        || !matches!(doc["status"].as_str()?, "CONDITIONAL" | "UNKNOWN")
    {
        return None;
    }
    let local = policy(root).ok()?;
    let w = &local["advisory"];
    if w["rules"] != rules.name()
        || w["snapshot"] != doc["snapshot"]
        || w["expires"].as_u64()? <= time().ok()?
        || w.as_object()?.len() != 4
    {
        return None;
    }
    let entries = w["roots"].as_object()?;
    let mut applied = BTreeMap::new();
    for (id, r) in doc["roots"].as_object()? {
        let reason = match r["evidence"].as_str()? {
            "verified" => continue,
            "trusted_boundary"
                if r["boundaries"]
                    .as_array()?
                    .iter()
                    .all(|v| v["reason"].is_null()) =>
            {
                "approved_condition"
            }
            "unknown"
                if r["reviewable"] == "literal_shift"
                    && r["boundaries"] == json!([])
                    && r["unresolved"] == json!([]) =>
            {
                "literal_shift"
            }
            _ => return None,
        };
        if entries.get(id)?.as_str()? != reason {
            return None;
        }
        applied.insert(id.as_str(), reason);
    }
    for issue in doc["diagnostics"].as_array()? {
        if issue["severity"] == "warning" {
            continue;
        }
        if issue["severity"] != "unknown"
            || issue["reason"] != "UNMODELED_ARITHMETIC"
            || applied.get(issue["symbol"].as_str()?) != Some(&"literal_shift")
        {
            return None;
        }
    }
    (!applied.is_empty() && entries.len() == applied.len() && policy(root).ok()? == local)
        .then(|| json!(applied))
}

/// Presence is only an inventory hint. Never report approval without resolving
/// the entire build graph and verifying the source and expiry in Policy::load.
pub fn policy_state(root: &Path) -> std::result::Result<&'static str, &'static str> {
    match policy(root) {
        Ok(Value::Null) => Ok("absent"),
        Ok(_) => Ok("present"),
        Err(_) => Err("UNPROTECTED_POLICY"),
    }
}
