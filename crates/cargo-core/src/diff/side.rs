//! One isolated, frozen Cargo graph. No user evidence store, no waiver,
//! no L2 execution. The only shared inputs are the toolchain and policy.
use super::*;
use crate::{
    binding, build, governance,
    project::Project,
    snapshot::{Snapshot, Toolchain},
};
use core_engine::{digest, Advice, Report};
use std::{collections::BTreeMap, env};

pub(super) struct Side {
    pub meta: Value,
    pub symbols: BTreeMap<String, Value>,
    pub inactive: Vec<String>,
    pub gaps: BTreeSet<String>,
}
pub(super) struct Copy {
    pub root: PathBuf,
    pub manifest: PathBuf,
    pub original: PathBuf,
    pub commit: String,
}

// Cargo IDs are evidence, not logical cross-revision keys. Restore just the
// exported directory path for local approvals. Dependency contents, versions,
// features, declarations and target are still checked independently.
fn uri(path: &Path) -> Result<String> {
    let s = path.to_str().ok_or(Blocked("PATH_ENCODING"))?;
    let s = if cfg!(windows) {
        s.trim_start_matches(r"\\?\").replace('\\', "/")
    } else {
        s.to_owned()
    };
    let mut u = String::from(if s.starts_with('/') {
        "path+file://"
    } else {
        "path+file:///"
    });
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || b"/-_.~:!$&'()*+,;=@".contains(&b) {
            u.push(b as char)
        } else {
            u.push_str(&format!("%{b:02X}"))
        }
    }
    Ok(u)
}
fn check_local(m: &Value, root: &Path, original: &Path, o: &mut Options) -> Result<()> {
    for p in m["packages"].as_array().ok_or(Fault("METADATA"))? {
        if !p["source"].is_null() {
            continue;
        }
        let dir = Path::new(p["manifest_path"].as_str().ok_or(Fault("METADATA"))?)
            .parent()
            .ok_or(Fault("METADATA"))?;
        let rel = crate::paths::relative(dir, root).ok_or(Blocked("EXTERNAL_PATH"))?;
        let id = p["id"].as_str().ok_or(Fault("METADATA"))?;
        let suffix = id
            .strip_prefix(&uri(dir)?)
            .filter(|s| s.starts_with('#'))
            .ok_or(Blocked("PACKAGE_URI"))?;
        o.diff_ids.insert(
            id.into(),
            format!(
                "{}{suffix}",
                uri(&original.join(rel))?.trim_end_matches('/')
            ),
        );
    }
    Ok(())
}
fn behavior(id: &str, p: &Project, s: &Snapshot, db: &Value) -> Value {
    let row = &db["symbols"][id];
    let clauses = &row["declared"]["pending_l2"];
    let binding = p.bindings.get(id);
    let adapter = p.adapters.get(id.split("::").next().unwrap_or(""));
    let tree = adapter.and_then(|(_, _, dir)| binding::tree(s, dir).ok());
    let error = binding.and_then(|b| binding::validate_one(p, s, db, id, b).err());
    let bound =
        clauses.as_array().is_some_and(|a| !a.is_empty()) && tree.is_some() && error.is_none();
    let mode = if bound {
        Some(
            binding
                .and_then(|b| b["mode"].as_str())
                .unwrap_or("reference"),
        )
    } else {
        None
    };
    json!({"mode":mode,"protocol":mode.map(|m|if m=="reference"{1}else{2}),
        "status":if error.is_some(){"invalid"}else if bound{"declared"}else{"absent"},
        "explicit":binding.is_some(),"tests":if bound{tree}else{None},
        "target":if bound{Some("core_verify")}else{None},"executed":false})
}
fn seal(
    p: &Project,
    s: &Snapshot,
    report: &Report,
    db: &Value,
    repo: &Path,
    commit: &str,
    m: &Value,
) -> Result<Side> {
    let coverage = &db["inventory"]["coverage"];
    if coverage["complete"] != true || coverage["R"] != report.roots {
        return Err(Blocked("INCOMPLETE_INVENTORY"));
    }
    let mut symbols = BTreeMap::new();
    let mut gaps = BTreeSet::new();
    let mut packages = BTreeMap::new();
    for (pkg, u) in &p.units {
        let package = m["packages"]
            .as_array()
            .and_then(|ps| ps.iter().find(|p| p["id"] == pkg.as_str()))
            .ok_or(Fault("METADATA"))?;
        let path = crate::paths::relative(
            Path::new(package["manifest_path"].as_str().ok_or(Fault("METADATA"))?),
            repo,
        )
        .ok_or(Blocked("PACKAGE_SOURCE"))?;
        let scope = json!({"package":package["name"],"target":u.name,"source":path.to_string_lossy().replace('\\',"/")});
        packages.insert(
            u.name.clone(),
            json!({"scope":scope,"package_id":pkg,"features":u.features}),
        );
    }
    let containers = matches!(
        s.binding["tools"]["rules"].as_str(),
        Some("v0.6" | "v0.8" | "v1.0")
    );
    for (id, r) in db["symbols"].as_object().ok_or(Fault("MISSING_SYMBOLS"))? {
        // A qualified impl is indexed as <unit::Type as unit::Trait>::method.
        let owner = if containers {
            id.strip_prefix('<').unwrap_or(id)
        } else {
            id
        };
        let unit = packages
            .get(owner.split("::").next().unwrap_or(""))
            .ok_or(Fault("UNKNOWN_UNIT"))?;
        let mut row = json!({"symbol":id,"scope":unit["scope"],"package_id":unit["package_id"],"public":r["public"],
            "signature":r["signature"],"entry":r["entry"]["action"],"declared":r["declared"],
            "calls":r["calls"],"evidence":r["evidence"],"behavior":behavior(id,p,s,db)});
        row["trust"] = json!(r["boundaries"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|b| {
                let digest =
                    if matches!(s.binding["tools"]["rules"].as_str(), Some("v0.8" | "v1.0"))
                        && b["guard"]["assumption"].is_string()
                    {
                        &b["guard"]["assumption"]
                    } else {
                        &b["digest"]
                    };
                json!({"id":b["id"],"version":b["version"],"digest":digest})
            })
            .collect::<Vec<_>>());
        if r["opaque"] == true || !r["calls"].is_array() {
            gaps.insert("INCOMPLETE_GRAPH".to_owned());
        }
        if !r["declared"].is_null()
            && (r["evidence"] == "unknown"
                || (r["evidence"] == "trusted_boundary"
                    && !matches!(s.binding["tools"]["rules"].as_str(), Some("v0.8" | "v1.0"))))
        {
            gaps.insert("INCOMPLETE_EVIDENCE".into());
        }
        if row["behavior"]["status"] == "invalid" {
            gaps.insert("INVALID_BINDING".into());
        }
        symbols.insert(id.clone(), row);
    }
    if p.bindings.keys().any(|id| !symbols.contains_key(id)) {
        gaps.insert("UNRESOLVED_BINDING".into());
    }
    if db["inventory"]["skipped"].as_array().is_some_and(|a| {
        a.iter()
            .any(|v| !symbols.contains_key(v.as_str().unwrap_or("")))
    }) {
        gaps.insert("INCOMPLETE_GRAPH".into());
    }
    let diagnostics: Vec<_> = report
        .diagnostics
        .iter()
        .filter(|d| d["severity"] != "warning")
        .map(|d| {
            let mut item = json!({"symbol":d["symbol"],"code":d["code"],"reason":d["reason"]});
            // Keep the witness on its original revision in local JSON only.
            if containers {
                item["path"] = d["path"].clone();
            }
            item
        })
        .collect();
    if diagnostics.iter().any(|d| d["code"] == "UNKNOWN") {
        gaps.insert("INCOMPLETE_EVIDENCE".into());
    }
    let inactive =
        serde_json::from_value(db["inactive"].clone()).map_err(|_| Fault("INVENTORY_FORMAT"))?;
    let mut meta = json!({"commit":commit,"snapshot":s.id,"lock":s.binding["lock"],"tools":s.binding["tools"],"config":s.binding["config"],
        "coverage":coverage,"units":packages,"diagnostics":diagnostics,"graph_complete":!gaps.contains("INCOMPLETE_GRAPH")});
    if matches!(s.binding["tools"]["rules"].as_str(), Some("v0.8" | "v1.0")) {
        meta["roots"] = crate::evidence::projection(db);
    }
    if !p.roles.scope.is_null() {
        meta["coverage"]["scope"] = p.roles.scope.clone();
    }
    if s.binding["tools"].get("platform").is_some() {
        meta["graph"] = s.binding["graph"].clone();
        meta["l2"] = json!({"executed":false});
    }
    Ok(Side {
        meta,
        symbols,
        inactive,
        gaps,
    })
}

impl Copy {
    fn enter<T>(&self, selected: &Options, work: impl FnOnce(&Path) -> Result<T>) -> Result<T> {
        // The CLI is single-threaded. Use the exact native spelling returned by
        // the OS (not the canonical Windows extended path) for Cargo IDs.
        let cwd = env::current_dir().map_err(|_| Fault("CWD"))?;
        env::set_current_dir(&self.root).map_err(|_| Blocked("MISSING_TREE"))?;
        let result = (|| {
            let repo = env::current_dir().map_err(|_| Fault("CWD"))?;
            #[cfg(windows)]
            let repo = {
                let name = repo.to_str().ok_or(Blocked("PATH_ENCODING"))?;
                let normal = PathBuf::from(name.strip_prefix(r"\\?\").unwrap_or(name));
                if !core_engine::source_path(&normal) {
                    return Err(Blocked("ISOLATION"));
                }
                normal
            };
            let path = repo.join(&self.manifest);
            if !path.is_file() {
                return Err(Blocked("MISSING_MANIFEST"));
            }
            let dir = path.parent().ok_or(Blocked("MISSING_MANIFEST"))?;
            for ancestor in dir.ancestors().take_while(|p| p.starts_with(&repo)) {
                if selected.rules != core_engine::Rules::V10
                    && ["rust-toolchain", "rust-toolchain.toml"]
                        .iter()
                        .any(|s| ancestor.join(s).exists())
                {
                    return Err(Blocked("TOOLCHAIN_OVERRIDE"));
                }
            }
            env::set_current_dir(dir).map_err(|_| Fault("CWD"))?;
            work(&repo)
        })();
        env::set_current_dir(cwd).map_err(|_| Fault("RESTORE_CWD"))?;
        result
    }
    fn inspect(
        &self,
        repo: &Path,
        options: &Options,
    ) -> Result<(Options, Value, Project, Snapshot)> {
        let mut o = options.clone();
        o.manifest = Some("Cargo.toml".into());
        let target = repo.with_file_name("build");
        o.preview_target = Some(target.clone());
        let m = match build::metadata_json(&o) {
            Err(Fault("CARGO_METADATA_OR_LOCK")) => return Err(Blocked("METADATA_OR_LOCK")),
            other => other?,
        };
        check_local(&m, repo, &self.original, &mut o)?;
        let p = Project::load(&m, &o)?;
        if crate::paths::relative(&p.root, repo).is_none()
            || !crate::paths::same_dir(&p.target, &target)
        {
            return Err(Blocked("ISOLATION"));
        }
        let snap = p.snapshot(&Toolchain::detect(&o)?)?;
        Ok((o, m, p, snap))
    }
    pub fn analyze(&self, options: &Options) -> Result<Side> {
        self.enter(options, |repo| {
            let (o, m, p, s) = self.inspect(repo, options)?;
            let mut report = Report::default();
            match build::check(&p, &o, &s.id, &mut report) {
                Ok(true) => (),
                Ok(false) => return Err(Blocked("COMPILE_ERROR")),
                Err(Fault("CARGO_CHECK" | "CARGO_FROZEN")) => {
                    return Err(Blocked("BUILD_UNAVAILABLE"))
                }
                Err(e) => return Err(e),
            }
            let analysis = core_engine::check_for_build(
                &p.root,
                p.units.values().cloned().collect(),
                &s.sources,
                &Value::Null,
                (o.rules, o.bare()),
                Some(Advice::Diff(s.binding["governance"]["entries"].clone())),
                &mut report,
            );
            if report.fault {
                return Err(Fault("ENGINE"));
            }
            seal(&p, &s, &report, &analysis.database, repo, &self.commit, &m)
        })
    }
    pub fn validate(&self, o: &Options, side: &Side) -> Result<()> {
        self.enter(o, |repo| {
            let (_, _, _, s) = self.inspect(repo, o)?;
            same_snapshot(&side.meta, &s.id)
        })
    }
}
pub(super) fn policy(root: &Path) -> Result<String> {
    Ok(digest(governance::policy(root)?.to_string()))
}

pub(super) fn same_snapshot(meta: &Value, id: &str) -> Result<()> {
    if meta["snapshot"] != id {
        return Err(Blocked("STALE"));
    }
    Ok(())
}
