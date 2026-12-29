//! Closed cross-build profile. Keep host SDK code and target units distinct.
use crate::{options::Options, project::Project, Error::Blocked, Result};
use core_engine::{digest, Rules};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
};

pub fn supported(t: &str) -> bool {
    matches!(t, "aarch64-unknown-none" | "x86_64-unknown-none")
}

impl Options {
    pub fn bare(&self) -> Option<&str> {
        self.target.as_deref().filter(|_| self.rules.supports_v8())
    }
}

// Check *before* Cargo sees a target-spec, wrapper or an implicit target.
// Only the dev profile with checked arithmetic is currently modelled.
pub fn preflight(o: &Options) -> Result<()> {
    if !o.rules.supports_v8() {
        return Ok(());
    }
    if o.bare().is_some_and(|t| !o.rules.bare_target(t)) {
        return Err(Blocked("UNSUPPORTED_TARGET"));
    }
    crate::governance::preflight()?;
    let cwd = env::current_dir().map_err(|_| Blocked("CWD"))?;
    o.verify_tools()?;
    if o.rules != Rules::V10 {
        for dir in cwd.ancestors() {
            for name in ["rust-toolchain", "rust-toolchain.toml"] {
                if !matches!(dir.join(name).symlink_metadata(), Err(e) if e.kind()==std::io::ErrorKind::NotFound)
                {
                    return Err(Blocked("TOOLCHAIN_OVERRIDE"));
                }
            }
        }
    }
    let home = crate::reuse::cargo_home(&cwd).ok_or(Blocked("CARGO_HOME"))?;
    for name in ["config", "config.toml"] {
        let path = home.join(name);
        if !matches!(path.symlink_metadata(), Err(e) if e.kind()==std::io::ErrorKind::NotFound) {
            // An isolated, offline registry mirror may describe only sources.
            // No compiler selection, target table, env or include is admitted.
            let bad = || Blocked("UNVERIFIED_COMPILER_CONFIG");
            let data = fs::read_to_string(&path).map_err(|_| bad())?;
            let cfg: toml::Value = data.parse().map_err(|_| bad())?;
            if !core_engine::source_path(&path)
                || !cfg
                    .as_table()
                    .is_some_and(|m| m.keys().all(|s| s == "source"))
            {
                return Err(bad());
            }
        }
    }
    if o.bare().is_some()
        && (o.release
            || o.advisory
            || env::vars_os().any(|(k, v)| {
                let k = k.to_string_lossy().to_ascii_uppercase();
                k.starts_with("CARGO_PROFILE_")
                    || k == "CARGO_BUILD_TARGET"
                    || (k == "RUSTFLAGS" && !v.is_empty())
            }))
    {
        return Err(Blocked("UNVERIFIED_COMPILER_CONFIG"));
    }
    Ok(())
}

pub fn manifest(root: &Path) -> Result<()> {
    let bad = || Blocked("UNVERIFIED_COMPILER_CONFIG");
    let data = fs::read_to_string(root.join("Cargo.toml")).map_err(|_| bad())?;
    let doc: toml::Value = data.parse().map_err(|_| bad())?;
    if let Some(dev) = doc.get("profile").and_then(|p| p.get("dev")) {
        let table = dev.as_table().ok_or_else(bad)?;
        for (key, val) in table {
            match key.as_str() {
                "panic" if val.as_str() == Some("abort") => (),
                "overflow-checks" if val.as_bool() == Some(true) => (),
                _ => return Err(bad()),
            }
        }
    }
    Ok(())
}

pub type Pins = BTreeMap<PathBuf, String>;

pub fn platform(
    t: &str,
    version: &str,
    cfg: &str,
    sysroot: &str,
    lib: &str,
    pins: &mut Pins,
) -> Result<Value> {
    let invalid = || Blocked("UNVERIFIED_TARGET");
    let arch = t.split_once('-').ok_or_else(invalid)?.0;
    let facts: BTreeSet<_> = cfg.lines().collect();
    let unique = |k: &str| facts.iter().filter(|s| s.starts_with(k)).count() == 1;
    if !Rules::V10.bare_target(t)
        || !version.lines().any(|s| {
            s.strip_prefix("release: ").is_some_and(|v| {
                !v.contains('-')
                    && v.split('.').count() == 3
                    && v.split('.').all(|n| n.parse::<u32>().is_ok())
            })
        })
        || ![
            "target_arch=",
            "target_endian=",
            "target_pointer_width=",
            "panic=",
            "target_os=",
        ]
        .into_iter()
        .all(unique)
        || !facts.contains(format!("target_arch=\"{arch}\"").as_str())
        || ![
            "target_pointer_width=\"64\"",
            "target_endian=\"little\"",
            "target_os=\"none\"",
            "panic=\"abort\"",
        ]
        .iter()
        .all(|s| facts.contains(s))
    {
        return Err(invalid());
    }
    let base = Path::new(sysroot.trim());
    let dir = Path::new(lib.trim());
    if !base.is_absolute()
        || dir != base.join("lib").join("rustlib").join(t).join("lib")
        || !dir.is_dir()
        || !core_engine::source_path(dir)
    {
        return Err(Blocked("TARGET_COMPONENT_MISSING"));
    }
    let mut roles = BTreeSet::new();
    for entry in fs::read_dir(dir).map_err(|_| invalid())? {
        let path = entry.map_err(|_| invalid())?.path();
        let name = path
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or_else(invalid)?;
        let Some((prefix, rest)) = name.split_once('-') else {
            continue;
        };
        if !matches!(prefix, "libcore" | "liballoc" | "libcompiler_builtins") {
            continue;
        }
        let (id, ext) = rest.split_once('.').ok_or_else(invalid)?;
        if id.is_empty()
            || !id.bytes().all(|b| b.is_ascii_hexdigit())
            || !matches!(ext, "rlib" | "rmeta")
            || !roles.insert((prefix.to_owned(), ext.to_owned()))
            || !core_engine::source_path(&path)
            || !path.is_file()
        {
            return Err(invalid());
        }
        let bytes = fs::read(&path).map_err(|_| invalid())?;
        if bytes.is_empty() {
            return Err(invalid());
        }
        pins.insert(path, digest(bytes));
    }
    if !["libcore", "liballoc", "libcompiler_builtins"]
        .iter()
        .all(|name| roles.contains(&(name.to_string(), "rlib".into())))
    {
        return Err(Blocked("TARGET_COMPONENT_MISSING"));
    }
    Ok(
        json!({"triple":t,"pointer_width":64,"endian":"little","panic":"abort","overflow_checks":true,
        "profile":"dev","cfg":facts,"sysroot":digest(base.as_os_str().as_encoded_bytes()),
        "libraries":digest(json!(pins).to_string())}),
    )
}

#[derive(Default)]
pub struct Graph {
    pub scope: Value,
    pub providers: BTreeMap<String, (String, PathBuf)>,
    // Package ID -> (target name, source, Cargo target kind). These are
    // identity checks, independent of the output directory naming scheme.
    pub host: BTreeMap<String, (String, PathBuf, String)>,
}

impl Graph {
    pub fn provider(&mut self, id: &str, p: &Value, root: &Path) -> Result<()> {
        let bad = || Blocked("UNVERIFIED_GUARD_DEPENDENCY");
        let [lib] = p["targets"].as_array().ok_or_else(bad)?.as_slice() else {
            return Err(bad());
        };
        let src = PathBuf::from(lib["src_path"].as_str().ok_or_else(bad)?);
        if !p["source"].is_null()
            || p["dependencies"] != json!([])
            || lib["kind"] != json!(["lib"])
            || !crate::paths::inside(&src, root)
            || !core_engine::source_path(&src)
        {
            return Err(bad());
        }
        self.providers.insert(
            id.into(),
            (lib["name"].as_str().ok_or_else(bad)?.into(), src),
        );
        Ok(())
    }

    pub fn add(&mut self, id: &str, p: &Value) -> Result<()> {
        if !matches!(p["name"].as_str(), Some("core-contracts" | "core-spec"))
            && !crate::trust::registry(p)
        {
            return Err(Blocked("UNVERIFIED_HOST_DEPENDENCY"));
        }
        let bad = || Blocked("HOST_GRAPH");
        if crate::trust::registry(p) {
            let root = Path::new(p["manifest_path"].as_str().ok_or_else(bad)?)
                .parent()
                .ok_or_else(bad)?;
            let tree = crate::governance::tree(root)?;
            let key = format!(
                "{}-{}",
                p["name"].as_str().ok_or_else(bad)?,
                p["version"].as_str().ok_or_else(bad)?
            );
            if !crate::preview::pool::CHAIN.contains(&(key.as_str(), tree.as_str())) {
                return Err(Blocked("SDK_DEPENDENCY_CHANGED"));
            }
        }
        let expected = if p["name"] == "core-contracts" {
            "proc-macro"
        } else {
            "lib"
        };
        let mut libs = p["targets"]
            .as_array()
            .ok_or_else(bad)?
            .iter()
            .filter(|a| a["kind"][0] == expected);
        let lib = libs.next().ok_or_else(bad)?;
        if libs.next().is_some() {
            return Err(bad());
        }
        self.host.insert(
            id.to_owned(),
            (
                lib["name"].as_str().ok_or_else(bad)?.to_owned(),
                lib["src_path"].as_str().ok_or_else(bad)?.into(),
                expected.into(),
            ),
        );
        Ok(())
    }
}

pub fn artifact(p: &Project, t: &str, event: &Value, seen: &mut BTreeSet<String>) -> Result<()> {
    let bad = || Blocked("ARTIFACT_MISMATCH");
    let id = event["package_id"].as_str().ok_or_else(bad)?;
    let a = &event["target"];
    let target = p.units.contains_key(id) || p.roles.providers.contains_key(id);
    if let Some((name, src)) = p.roles.providers.get(id) {
        if a["name"] != *name
            || a["kind"] != json!(["lib"])
            || !crate::paths::source(a["src_path"].as_str(), src)
        {
            return Err(bad());
        }
    }
    if let Some(u) = p.units.get(id) {
        if a["name"] != u.name
            || a["kind"] != json!(["lib"])
            || !crate::paths::source(a["src_path"].as_str(), &u.src)
        {
            return Err(bad());
        }
    }
    let base = if target {
        p.target.join(t)
    } else {
        p.target.clone()
    }
    .join("debug");
    let kind = a["kind"][0].as_str().ok_or_else(bad)?;
    let mut script = false;
    if !target {
        let (name, src, role) = p.roles.host.get(id).ok_or_else(bad)?;
        script = kind == "custom-build"
            && matches!(
                name.as_str(),
                "proc_macro2" | "quote" | "syn" | "unicode_ident"
            );
        if !script
            && (a["name"] != *name
                || kind != role
                || !crate::paths::source(a["src_path"].as_str(), src))
        {
            return Err(bad());
        }
    }
    let files = event["filenames"].as_array().ok_or_else(bad)?;
    if files.is_empty() || (!script && seen.contains(id)) {
        return Err(bad());
    }
    for file in files {
        let path = Path::new(file.as_str().ok_or_else(bad)?);
        if !crate::paths::inside(path, &base)
            || !path.is_file()
            || !crate::paths::direct(path)
            || !path.metadata().is_ok_and(|m| m.len() > 0)
        {
            return Err(bad());
        }
    }
    if !script {
        let ext = match (target, kind) {
            (true, "lib") => "rmeta",
            (false, "proc-macro") => env::consts::DLL_EXTENSION,
            (false, "lib") => "rlib",
            _ => return Err(bad()),
        };
        let name = a["name"].as_str().ok_or_else(bad)?;
        let prefix = if kind == "proc-macro" {
            env::consts::DLL_PREFIX
        } else {
            "lib"
        };
        let stem = format!("{prefix}{name}-");
        let suffix = format!(".{ext}");
        let matches = files
            .iter()
            .filter_map(|f| Path::new(f.as_str()?).file_name()?.to_str())
            .filter(|file| {
                file.strip_prefix(&stem)
                    .and_then(|s| s.strip_suffix(&suffix))
                    .is_some_and(|hash| {
                        !hash.is_empty() && hash.bytes().all(|b| b.is_ascii_hexdigit())
                    })
            })
            .count();
        if matches != 1 {
            return Err(bad());
        }
        seen.insert(id.into());
    }
    Ok(())
}

// A successful exit is insufficient. Require the selected units and
// the entire reviewed host closure on this invocation, even for fresh crates.
pub fn complete(p: &Project, seen: &BTreeSet<String>) -> Result<()> {
    if p.units
        .keys()
        .chain(p.roles.providers.keys())
        .any(|id| !seen.contains(id))
    {
        return Err(Blocked("ARTIFACT_MISMATCH"));
    }
    if p.units.values().any(|u| u.contract_macro)
        && (p.roles.host.keys().any(|id| !seen.contains(id))
            || ["core_contracts", "core_spec"]
                .iter()
                .any(|name| !p.roles.host.values().any(|(n, _, _)| n == name)))
    {
        return Err(Blocked("MISSING_HOST_ARTIFACT"));
    }
    Ok(())
}

#[cfg(test)]
mod tests;
