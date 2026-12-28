//! The receipt proposes a separate digest for each permitted caller. Only
//! the protected policy file grants it. Never cache a permit as an L1 proof.
use super::*;

pub(super) struct Proposal {
    row: Value,
    permit: Value,
    identity: String,
    shape: Option<&'static str>,
    reason: Option<&'static str>,
    display: bool,
}

// Restore the review checkout's package IDs when diff runs in an export.
// Neither the selected build nor any file content is normalized away.
fn graph(m: &Value, o: &Options) -> Result<String> {
    let canonical = |id: &str| o.diff_ids.get(id).cloned().unwrap_or_else(|| id.into());
    let mut graph = BTreeMap::new();
    for node in list(&m["resolve"], "nodes")? {
        let mut edges = BTreeMap::new();
        for edge in list(node, "deps")? {
            edges.insert(
                (text(edge, "name")?, canonical(text(edge, "pkg")?)),
                &edge["dep_kinds"],
            );
        }
        graph.insert(
            canonical(text(node, "id")?),
            json!([node["features"], edges.into_iter().collect::<Vec<_>>()]),
        );
    }
    Ok(digest(json!(graph).to_string()))
}

fn effects(r: &Value) -> bool {
    let (scope, pre, order) = match r["family"].as_str() {
        Some("SpinLockGuard") => ("lock,owner", "exclusive-owner", "acquire-release"),
        Some("IrqGuard") => ("cpu,context,level,saved", "current-cpu-saved-state", "lifo"),
        _ => return false,
    };
    r["scope"] == scope
        && r["precondition"] == pre
        && r["order"] == order
        && r["reads"] == json!([scope])
        && r["writes"] == json!([scope])
        && r["invalidates"] == json!([scope])
        && r["no_alloc"] == true
        && r["no_panic"] == true
        && r["no_callback"] == true
        && r["no_unwind"] == true
}

impl Proposal {
    pub(super) fn new(
        r: &Value,
        dep: Option<(&str, &External<'_>)>,
        local: &Value,
        o: &Options,
        m: &Value,
    ) -> Result<Self> {
        let id = text(r, "id")?;
        let permit = &local["boundaries"][id];
        let mut shape = None;
        let mut provider = Value::Null;
        let mut reason = Some("BOUNDARY_IDENTITY");
        if let Some((_, d)) = dep {
            let p = d.package;
            provider = json!([p["name"], p["version"], d.hash, d.features]);
            if p["name"] == r["package"]
                && p["version"] == r["package_version"]
                && r["source"] == "path"
                && p["source"].is_null()
                && p["dependencies"] == json!([])
                && crate::paths::inside(&d.src, Path::new(text(m, "workspace_root")?))
                && list(p, "targets")?.len() == 1
                && p["targets"][0]["kind"] == json!(["lib"])
                && crate::paths::source(p["targets"][0]["src_path"].as_str(), &d.src)
            {
                let src = fs::read_to_string(&d.src).map_err(|_| Blocked("GUARD_SOURCE"))?;
                shape = core_engine::guard_profile(&src, r);
                reason = if shape.is_none() || r["drop"] != json!(shape) {
                    Some("BOUNDARY_SIGNATURE")
                } else if !effects(r) {
                    Some("BOUNDARY_EFFECTS")
                } else {
                    None
                };
            }
        }
        for k in [
            "owner", "review", "version", "binding", "path", "release", "target",
        ] {
            text(r, k)?;
        }
        let roots = list(r, "roots")?;
        if roots.is_empty()
            || roots.iter().any(|v| v.as_str().is_none_or(str::is_empty))
            || roots
                .iter()
                .filter_map(Value::as_str)
                .collect::<BTreeSet<_>>()
                .len()
                != roots.len()
        {
            return Err(Blocked("BOUNDARY_ROOT"));
        }
        let mut manifests = BTreeMap::new();
        for p in list(m, "packages")? {
            let pid = text(p, "id")?;
            if list(m, "workspace_members")?.contains(&p["id"]) {
                let file =
                    fs::read(text(p, "manifest_path")?).map_err(|_| Blocked("GUARD_SOURCE"))?;
                manifests.insert(
                    o.diff_ids.get(pid).map_or(pid, String::as_str),
                    digest(file),
                );
            }
        }
        let identity =
            digest(json!(["guard-v1", r, provider, graph(m, o)?, manifests]).to_string());
        Ok(Self {
            row: r.clone(),
            permit: permit.clone(),
            identity,
            shape,
            reason,
            display: o.display_boundaries,
        })
    }

    pub(super) fn bind(
        &self,
        build: &Value,
        sources: &BTreeMap<PathBuf, String>,
        root: &Path,
        entries: &mut BTreeMap<String, Value>,
    ) -> Result<()> {
        let row = &self.row;
        let t = &build["tools"];
        let actual = t["platform"].get("triple").unwrap_or(&t["host"]);
        let mut files = BTreeMap::new();
        for (file, hash) in sources {
            let path = crate::paths::relative(file, root)
                .and_then(Path::to_str)
                .ok_or(Blocked("GUARD_SOURCE"))?;
            files.insert(path.replace('\\', "/"), hash);
        }
        let manifest = fs::read(root.join("Cargo.toml")).map_err(|_| Blocked("GUARD_SOURCE"))?;
        let build_id =
            digest(json!([t, build["lock"], build["config"], files, digest(manifest)]).to_string());
        let now = time()?;
        let permit = &self.permit;
        let generation = row["generation"].as_u64().filter(|n| *n > 0);
        let mut reason = self.reason;
        if row["target"] != *actual {
            reason = Some("BOUNDARY_TARGET")
        } else if row["expires"].as_u64().is_none_or(|v| v <= now) {
            reason = Some("BOUNDARY_EXPIRED")
        } else if generation.is_none()
            || permit["generation"] != row["generation"]
            || permit["expires"] != row["expires"]
        {
            reason = Some("BOUNDARY_UNAPPROVED");
        } else if self.display && permit["display"] != true {
            reason = Some("BOUNDARY_DISPLAY")
        }
        // Only compare the trust assumptions across two independently
        // approved revisions. The full per-root digest still binds all sources.
        let assumption = if row["per_target"] == true {
            Some(digest(
                json!([self.identity, t, build["lock"], build["config"]]).to_string(),
            ))
        } else {
            None
        };
        let mut grants = BTreeMap::new();
        for name in list(row, "roots")? {
            let caller = name.as_str().ok_or(Blocked("BOUNDARY_ROOT"))?;
            let token = digest(json!([self.identity, build_id, caller]).to_string());
            let allowed = &permit["grants"][caller];
            let present = allowed == &token
                || (row["per_target"] == true
                    && allowed.as_array().is_some_and(|pins| {
                        !pins.is_empty()
                            && pins.len() <= 32
                            && pins.iter().all(|x| {
                                x.as_str().is_some_and(|s| {
                                    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
                                })
                            })
                            && pins.iter().any(|x| x == &token)
                    }));
            grants.insert(
                caller,
                json!({"digest":token,"approved":reason.is_none() && present}),
            );
        }
        let (unit, alias) = text(row, "binding")?
            .split_once("::")
            .ok_or(Blocked("BAD_BINDING"))?;
        for (operation, key) in [("acquire", "path"), ("release", "release")] {
            let call = format!("{unit}::@{alias}::{}", text(row, key)?);
            let info = json!({"kind":"guard","id":row["id"],"version":row["version"],"family":row["family"],
                "operation":operation,"drop":self.shape,"reason":reason,"target":actual,
                "scope":row["scope"],"returns":row["returns"],"generation":generation,"expires":row["expires"],
                "assumption":assumption,"build":build_id,"identity":self.identity,"grants":grants});
            if entries.insert(call, info).is_some() {
                return Err(Blocked("CONFLICTING_BOUNDARY"));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn guard_effects_are_closed() {
        let mut r = json!({"family":"IrqGuard","scope":"cpu,context,level,saved","order":"lifo","precondition":"current-cpu-saved-state",
            "reads":["cpu,context,level,saved"],"writes":["cpu,context,level,saved"],"invalidates":["cpu,context,level,saved"],
            "no_alloc":true,"no_panic":true,"no_callback":true,"no_unwind":true});
        assert!(effects(&r));
        for k in [
            "scope",
            "precondition",
            "order",
            "reads",
            "writes",
            "invalidates",
            "no_unwind",
            "no_callback",
        ] {
            let prev = r[k].take();
            assert!(!effects(&r));
            r[k] = prev;
        }
    }
}
