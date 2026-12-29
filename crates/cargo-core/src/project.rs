//! Cargo is authoritative for packages, dependency names and compilation units.
use crate::{options::Options, Error, Result};
use core_engine::Unit;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
};
use Error::{Blocked, Fault};

pub struct Project {
    pub roles: crate::bare::Graph,
    pub policy: Option<crate::governance::Policy>,
    pub root: PathBuf,
    pub materials: BTreeMap<String, PathBuf>,
    pub units: BTreeMap<String, Unit>,
    pub features: BTreeMap<String, BTreeSet<String>>,
    pub pinned: BTreeSet<PathBuf>,
    pub target: PathBuf,
    pub graph: String,
    pub replacements: Value,
    pub bindings: crate::binding::Bindings,
    pub extra: BTreeSet<PathBuf>,
    pub adapters: BTreeMap<String, (String, String, PathBuf)>,
}
fn array(v: &Value) -> Result<&[Value]> {
    v.as_array().map(Vec::as_slice).ok_or(Fault("BAD_METADATA"))
}
fn text(v: &Value) -> Result<&str> {
    v.as_str().ok_or(Fault("BAD_METADATA"))
}
pub fn features(v: &Value) -> Result<BTreeSet<String>> {
    array(v)?
        .iter()
        .map(|x| text(x).map(str::to_owned))
        .collect()
}

// Retain the selected unit's *resolved* closure before inspecting SDK roles.
// The full, unfiltered graph still participates in the snapshot.
fn library_view(m: &Value, package: &str) -> Result<(Value, Value, BTreeSet<PathBuf>)> {
    let members = array(&m["workspace_members"])?;
    let packages = array(&m["packages"])?;
    let nodes = array(&m["resolve"]["nodes"])?;
    let fail = || Blocked("PACKAGE_SELECTION");
    let mut candidates = packages
        .iter()
        .filter(|p| p["name"] == package && members.contains(&p["id"]));
    let chosen = candidates.next().ok_or_else(fail)?;
    if candidates.next().is_some() {
        return Err(fail());
    }
    let mut pending = vec![text(&chosen["id"])?];
    let mut keep = BTreeSet::new();
    while let Some(id) = pending.pop() {
        if !keep.insert(id.to_owned()) {
            continue;
        }
        let node = nodes.iter().find(|n| n["id"] == id).ok_or_else(fail)?;
        for edge in array(&node["deps"])? {
            pending.push(text(&edge["pkg"])?);
        }
    }
    let mut omitted = Vec::new();
    let mut manifests = BTreeSet::new();
    let mut selected = None;
    let mut deps = Vec::new();
    for p in packages.iter().filter(|p| members.contains(&p["id"])) {
        let manifest = PathBuf::from(text(&p["manifest_path"])?);
        if !crate::paths::inside(&manifest, Path::new(text(&m["workspace_root"])?))
            || !core_engine::source_path(&manifest)
        {
            return Err(fail());
        }
        manifests.insert(manifest);
        let active = keep.contains(text(&p["id"])?);
        let mut libs = 0;
        let targets = array(&p["targets"])?;
        for t in targets {
            let entry = serde_json::json!({"package":p["name"],"name":t["name"],"kind":t["kind"]});
            if t["kind"] == serde_json::json!(["lib"]) && active {
                // A bin reusing the library source is not a separate entry point.
                if targets
                    .iter()
                    .any(|other| other["kind"][0] == "bin" && other["src_path"] == t["src_path"])
                {
                    return Err(Blocked("UNCOVERED_BOOT_ENTRY"));
                }
                libs += 1;
                if p["id"] == chosen["id"] {
                    selected = Some(entry);
                } else {
                    deps.push(entry);
                }
            } else if t["kind"][0] == "custom-build" && active {
                return Err(Blocked("UNAPPROVED_BUILD"));
            } else {
                omitted
                    .push(serde_json::json!({"target":entry,"reason":"OUTSIDE_SELECTED_LIBRARY"}));
            }
        }
        if active && libs != 1 {
            return Err(fail());
        }
    }
    let mut view = m.clone();
    let retain = |v: &Value| v.as_str().is_some_and(|id| keep.contains(id));
    view["workspace_members"]
        .as_array_mut()
        .ok_or_else(fail)?
        .retain(retain);
    view["packages"]
        .as_array_mut()
        .ok_or_else(fail)?
        .retain(|p| retain(&p["id"]));
    view["resolve"]["nodes"]
        .as_array_mut()
        .ok_or_else(fail)?
        .retain(|n| retain(&n["id"]));
    for p in view["packages"].as_array_mut().ok_or_else(fail)? {
        if members.contains(&p["id"]) {
            p["targets"]
                .as_array_mut()
                .ok_or_else(fail)?
                .retain(|t| t["kind"][0] != "bin");
        }
    }
    let node = nodes
        .iter()
        .find(|n| n["id"] == chosen["id"])
        .ok_or_else(fail)?;
    let scope = serde_json::json!({"selected":selected.ok_or_else(fail)?,"dependencies":deps,
        "features":node["features"],"uncovered":omitted,"workspace_complete":false});
    Ok((view, scope, manifests))
}

impl Project {
    pub fn load(m: &Value, o: &Options) -> Result<Self> {
        let original = m;
        let view = if o.lib {
            Some(library_view(
                m,
                o.package.as_deref().ok_or(Blocked("PACKAGE_SELECTION"))?,
            )?)
        } else {
            None
        };
        let m = view.as_ref().map_or(m, |v| &v.0);
        let root = PathBuf::from(text(&m["workspace_root"])?);
        if o.lib
            && !crate::paths::same_dir(&root, &std::env::current_dir().map_err(|_| Blocked("CWD"))?)
        {
            return Err(Blocked("WORKSPACE_ROOT"));
        }
        let members = array(&m["workspace_members"])?;
        let mut roles = crate::bare::Graph::default();
        if o.bare().is_some() {
            crate::bare::manifest(&root)?;
            if m["metadata"]["core"]["trusted_boundary"]
                .as_array()
                .is_some_and(|rows| rows.iter().any(|row| row["kind"] != "guard"))
            {
                return Err(Blocked("UNBOUND_TARGET_POLICY"));
            }
        }
        let proposed = &m["metadata"]["core"]["trusted_boundary"];
        let declared = &m["metadata"]["core"]["l2_bindings"];
        if !o.agent_v3
            && (!declared.is_null()
                || !proposed.is_null()
                || m["metadata"]["core"]["mixed"] == true)
        {
            return Err(Blocked("REQUIRES_CORE_AGENT_V3"));
        }
        let bindings = if o.command == "diff" {
            crate::binding::inventory(declared)?
        } else {
            crate::binding::parse(declared)?
        };
        let policy = o
            .agent_v3
            .then(|| crate::governance::Policy::load(m, o))
            .transpose()?;
        let mut units = BTreeMap::new();
        let mut pinned_files = BTreeSet::new();
        if let Some((_, scope, manifests)) = &view {
            roles.scope = scope.clone();
            pinned_files.extend(manifests.iter().cloned());
        }
        let mut extra = BTreeSet::new();
        let mut adapters = BTreeMap::new();
        let mut cli = BTreeSet::new();
        let mut sdk = crate::trust::Sdk::default();
        let mut materials = BTreeMap::new();
        let mut macro_id = None;
        let mut trusted = BTreeMap::new();
        let mut names = BTreeSet::new();
        let mut built_features = BTreeMap::new();
        for package in array(&m["packages"])? {
            let id = text(&package["id"])?;
            if !members.contains(&package["id"]) {
                let dir = Path::new(text(&package["manifest_path"])?)
                    .parent()
                    .ok_or(Fault("BAD_MANIFEST"))?;
                materials.insert(id.to_owned(), dir.to_owned());
                if o.bare().is_some() {
                    if policy.as_ref().is_some_and(|p| p.external.contains(id)) {
                        if !proposed.as_array().is_some_and(|rows| {
                            rows.iter()
                                .any(|r| r["kind"] == "guard" && r["package"] == package["name"])
                        }) {
                            return Err(Blocked("UNBOUND_TARGET_POLICY"));
                        }
                        roles.provider(id, package, &root)?;
                    } else {
                        roles.add(id, package)?;
                    }
                }
            }
            if crate::trust::registry(package) {
                trusted.insert(id, text(&package["name"])?);
                continue;
            }
            if !members.contains(&package["id"]) {
                if policy.as_ref().is_some_and(|p| p.external.contains(id)) {
                    continue;
                }
                sdk.add(package, id, &mut pinned_files)?;
                // Archived SDK support applies only to the frozen generation.
                if o.rules == core_engine::Rules::V10
                    && package["version"] != env!("CARGO_PKG_VERSION")
                {
                    return Err(Blocked("SDK_VERSION"));
                }
                trusted.insert(id, text(&package["name"])?);
                if package["name"] == "core-contracts" && macro_id.replace(id).is_some() {
                    return Err(Blocked("MULTIPLE_MACROS"));
                }
                continue;
            }
            let targets = array(&package["targets"])?;
            let manifest = crate::paths::anchor(Path::new(text(&package["manifest_path"])?), &root);
            let dir = manifest.parent().ok_or(Fault("BAD_MANIFEST"))?;
            if dir.join("tests").is_dir() {
                extra.insert(dir.join("tests"));
            }
            if o.bare().is_some() && targets.iter().any(|t| t["kind"][0] == "bin") {
                return Err(Blocked("UNCOVERED_BOOT_ENTRY"));
            }
            if package["metadata"]["core"]["role"] == "cli"
                && targets.len() == 1
                && targets[0]["kind"][0] == "bin"
                && crate::paths::source(
                    Some(text(&targets[0]["src_path"])?),
                    &dir.join("src/main.rs"),
                )
            {
                pinned_files.insert(manifest.clone());
                extra.insert(dir.join("src"));
                cli.insert(id);
                continue;
            }
            if targets.iter().any(|t| {
                !matches!(
                    t["kind"][0].as_str(),
                    Some("lib" | "test" | "example" | "bench")
                )
            }) {
                return Err(Blocked("UNSUPPORTED_BUILD_TARGET"));
            }
            let libs: Vec<_> = targets.iter().filter(|t| t["kind"][0] == "lib").collect();
            if libs.len() != 1 || !matches!(libs[0]["edition"].as_str(), Some("2021" | "2024")) {
                return Err(Blocked("LIB_REQUIRED"));
            }
            let t = libs[0];
            let name = text(&t["name"])?.to_owned();
            let src = crate::paths::anchor(Path::new(text(&t["src_path"])?), &root);
            if !names.insert(name.clone())
                || (name == "alloc")
                || matches!(name.as_str(), "core" | "std" | "core_contracts")
                || !src.starts_with(&root)
                || !core_engine::source_path(&src)
            {
                return Err(Blocked("AMBIGUOUS_UNIT"));
            }
            pinned_files.insert(manifest.clone());
            if targets.iter().any(|t| {
                t["kind"][0] == "test"
                    && t["name"] == "core_verify"
                    && crate::paths::source(
                        t["src_path"].as_str(),
                        &dir.join("tests/core_verify.rs"),
                    )
            }) {
                adapters.insert(
                    name.clone(),
                    (
                        id.to_owned(),
                        text(&package["name"])?.to_owned(),
                        dir.to_owned(),
                    ),
                );
            }
            units.insert(
                id.to_owned(),
                Unit {
                    name,
                    src,
                    deps: BTreeMap::new(),
                    contract_macro: false,
                    features: BTreeSet::new(),
                },
            );
        }
        if units.is_empty() || units.len() + cli.len() != members.len() {
            return Err(Blocked("INCOMPLETE_WORKSPACE"));
        }
        let nodes = array(&m["resolve"]["nodes"])?;
        sdk.validate(nodes)?;
        for node in nodes {
            let id = text(&node["id"])?;
            if policy.as_ref().is_some_and(|p| p.external.contains(id)) {
                continue;
            }
            if cli.contains(id) {
                for edge in array(&node["deps"])? {
                    if !units.contains_key(text(&edge["pkg"])?) {
                        return Err(Blocked("UNVERIFIED_CLI_DEP"));
                    }
                }
                continue;
            }
            if !units.contains_key(id) {
                // A matching manifest alone is insufficient when it inherits dependencies.
                for edge in array(&node["deps"])? {
                    let target = text(&edge["pkg"])?;
                    let expected = trusted
                        .get(target)
                        .ok_or(Blocked("UNTRUSTED_TOOL_DEPENDENCY"))?;
                    if text(&edge["name"])? != expected.replace('-', "_") {
                        return Err(Blocked("UNTRUSTED_TOOL_ALIAS"));
                    }
                }
                continue;
            }
            let active = features(&node["features"])?;
            units.get_mut(id).unwrap().features = active.clone();
            built_features.insert(id.to_owned(), active);
            for edge in array(&node["deps"])? {
                let alias = text(&edge["name"])?;
                let to = text(&edge["pkg"])?;
                if !array(&edge["dep_kinds"])?
                    .iter()
                    .any(|k| k["kind"].is_null() && (k["target"].is_null() || o.bare().is_some()))
                {
                    return Err(Blocked("CONDITIONAL_DEPENDENCY"));
                }
                if Some(to) == macro_id && alias == "core_contracts" {
                    units.get_mut(id).unwrap().contract_macro = true;
                    continue;
                }
                let name = if policy.as_ref().is_some_and(|p| p.external.contains(to)) {
                    if matches!(
                        alias,
                        "Box"
                            | "drop"
                            | "Option"
                            | "Result"
                            | "Some"
                            | "Ok"
                            | "None"
                            | "Err"
                            | "Drop"
                            | "panic"
                            | "u8"
                            | "u16"
                            | "u32"
                            | "u64"
                            | "usize"
                            | "i8"
                            | "i16"
                            | "i32"
                            | "i64"
                            | "isize"
                            | "bool"
                    ) {
                        return Err(Blocked("AMBIGUOUS_DEPENDENCY"));
                    }
                    format!("@{alias}")
                } else {
                    units
                        .get(to)
                        .ok_or(Blocked("NON_WORKSPACE_EDGE"))?
                        .name
                        .clone()
                };
                if matches!(alias, "std" | "core" | "core_contracts")
                    || (alias == "alloc")
                    || units
                        .get_mut(id)
                        .unwrap()
                        .deps
                        .insert(alias.to_owned(), name)
                        .is_some()
                {
                    return Err(Blocked("AMBIGUOUS_DEPENDENCY"));
                }
            }
        }
        if units.len() != built_features.len() {
            return Err(Blocked("MISSING_UNIT"));
        }
        if let Some(pkg) = &o.package {
            let mut candidates = array(&m["packages"])?
                .iter()
                .filter(|p| p["name"] == *pkg && members.contains(&p["id"]));
            let first = candidates.next().ok_or(Blocked("PACKAGE_SELECTION"))?;
            if candidates.next().is_some() {
                return Err(Blocked("PACKAGE_SELECTION"));
            }
            let mut keep = BTreeSet::from([units
                .get(text(&first["id"])?)
                .ok_or(Blocked("PACKAGE_SELECTION"))?
                .name
                .clone()]);
            loop {
                let n = keep.len();
                for u in units.values() {
                    if keep.contains(&u.name) {
                        keep.extend(u.deps.values().cloned());
                    }
                }
                if n == keep.len() {
                    break;
                }
            }
            units.retain(|_, u| keep.contains(&u.name));
        }
        let m = original;
        Ok(Self {
            roles,
            policy,
            bindings,
            materials,
            root,
            units,
            features: built_features,
            extra,
            adapters,
            pinned: pinned_files,
            target: PathBuf::from(text(&m["target_directory"])?),
            // Cargo already includes the root manifest in the input snapshot.
            replacements: m["metadata"]["core"]["replacements"].clone(),
            graph: core_engine::digest(
                serde_json::json!([
                    m["workspace_root"],
                    m["packages"],
                    m["resolve"],
                    m["workspace_members"]
                ])
                .to_string(),
            ),
        })
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn duplicate_workspace_package_is_not_a_selection() {
        let graph = serde_json::json!({"workspace_members":["a","b"],"resolve":{"nodes":[]},
            "packages":[{"name":"lib","id":"a"},{"name":"lib","id":"b"}]});
        assert!(matches!(
            super::library_view(&graph, "lib"),
            Err(super::Blocked("PACKAGE_SELECTION"))
        ));
    }
}
