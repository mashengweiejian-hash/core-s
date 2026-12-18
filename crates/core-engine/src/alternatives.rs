//! ALLOC/PANIC advice is a post-pass over failed paths. The manifest is an
//! explicit relation between Cargo library symbols, never a proof.
use super::{operations::param, proof::Evidence, *};
use serde::Deserialize;
use syn::{ReturnType, Type, Visibility};
mod safety;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Relation {
    from: String,
    to: String,
    #[serde(default)]
    propagate: bool,
    #[serde(default)]
    nonzero: Vec<usize>,
}

#[derive(PartialEq)]
struct Output {
    value: String,
    residual: Option<String>,
}

impl Index {
    fn output_shape(&self, f: &Function) -> Option<Output> {
        let key = |t: &Type| {
            if matches!(t,Type::Tuple(t) if t.elems.is_empty()) {
                Some("()".to_owned())
            } else {
                self.ty_key(f, t)
            }
        };
        let plain = |value| Output {
            value,
            residual: None,
        };
        let ReturnType::Type(_, t) = &f.body.sig.output else {
            return Some(plain("()".into()));
        };
        if let Type::Path(p) = &**t {
            if p.qself.is_some() {
                return None;
            }
            for tag in ["Option", "Result"] {
                if let Some(args) = walk::plain_sum(self, f, &p.path, tag) {
                    let residual = match (tag, args.as_slice()) {
                        ("Option", [_]) => "Option".to_owned(),
                        ("Result", [_, err]) => format!("Result<{}>", key(err)?),
                        _ => return None,
                    };
                    return Some(Output {
                        value: key(args[0])?,
                        residual: Some(residual),
                    });
                }
            }
        }
        Some(plain(key(t)?))
    }

    fn same_inputs(&self, old: &Function, new: &Function) -> Option<()> {
        let a = &old.body.sig.inputs;
        let b = &new.body.sig.inputs;
        if a.len() != b.len() {
            return None;
        }
        for (l, r) in a.iter().zip(b) {
            let (x, t) = param(l)?;
            let (y, u) = param(r)?;
            let consumes = |f: &Function, n: &String| {
                f.contract.as_ref().is_some_and(|c| c.consume.contains(n))
            };
            if self.ty_key(old, t)? != self.ty_key(new, u)?
                || consumes(old, &x) != consumes(new, &y)
            {
                return None;
            }
        }
        Some(())
    }

    fn guarantees(&self, root: &Function, op: &str, code: &str) -> Option<Vec<&'static str>> {
        let want = root.contract.as_ref()?;
        let have = self.functions.get(op)?.contract.as_ref()?;
        if ((code == "ALLOC" || want.no_alloc) && !have.no_alloc)
            || ((code == "PANIC" || want.no_panic) && !have.no_panic)
        {
            return None;
        }
        let mut out = vec![];
        if have.no_alloc {
            out.push("no_alloc");
        }
        if have.no_panic {
            out.push("no_panic");
        }
        if !have.consume.is_empty() {
            out.push("must_consume");
        }
        Some(out)
    }

    fn replacement(
        &self,
        root: &Function,
        site: &Value,
        rel: &Relation,
        code: &str,
        ev: &Evidence,
    ) -> Option<Value> {
        let old = self.functions.get(&rel.from)?;
        let op = self.functions.get(&rel.to)?;
        let path = self.public_path(root, &rel.to)?;
        if op.body.sig.ident.to_string().starts_with("wrapping_") {
            return None;
        }
        if !matches!(op.body.vis, Visibility::Public(_))
            || ev.visited.contains(&rel.from)
            || ev.visited.contains(site["scope"].as_str()?)
            || ev.exits.is_empty()
        {
            return None;
        }
        let guarantees = self.guarantees(root, &rel.to, code)?;
        self.same_inputs(old, op)?;
        let before = self.output_shape(old)?;
        let after = self.output_shape(op)?;
        // Never interpret an unconditional success wrapper as error handling.
        if after.residual.is_some() && !(ev.exits.contains("Err") || ev.exits.contains("None")) {
            return None;
        }
        if rel.propagate {
            if before.residual.is_some() || after.residual.is_none() || before.value != after.value
            {
                return None;
            }
        } else if before != after {
            return None;
        }
        if before.residual.is_some() && !safety::forwarded(root, site["start"].as_u64()? as usize) {
            return None;
        }
        if !safety::transparent(self, op, after.residual.is_some()) {
            return None;
        }
        let mut result = json!({"kind":"replace","symbol":rel.to,"call_path":path,
            "arguments":site["arguments"],"propagate":rel.propagate,"guarantees":guarantees,
            "behavior":"UNVERIFIED"});
        if !rel.nonzero.is_empty() {
            result["nonzero"] = json!(rel.nonzero)
        }
        Some(result)
    }

    pub(super) fn decorate(
        &self,
        d: &mut Value,
        policy: &Value,
        proofs: &BTreeMap<String, Evidence>,
        failed: &BTreeMap<String, Vec<Value>>,
    ) {
        let w = d
            .as_object_mut()
            .unwrap()
            .remove("_witness")
            .unwrap_or_default();
        let Some(id) = d["symbol"].as_str().map(str::to_owned) else {
            return;
        };
        let Some(root) = self.functions.get(&id) else {
            return;
        };
        let public =
            matches!(root.body.vis, Visibility::Public(_)) && self.public_path(root, &id).is_some();
        d["public_root"] = json!(public);
        if d["code"] == "MUST_EXIT" {
            let visible = d["site"]["scope"] == id;
            if let Some(ops) = d["available_operations"].as_array_mut() {
                ops.retain_mut(|op| {
                    if !op["symbol"]
                        .as_str()
                        .and_then(|s| proofs.get(s))
                        .is_some_and(|ev| safety::no_fallback(self, ev))
                    {
                        return false;
                    }
                    let Some(g) = op["symbol"]
                        .as_str()
                        .and_then(|s| self.guarantees(root, s, "MUST_EXIT"))
                    else {
                        return false;
                    };
                    op["kind"] = json!("insert");
                    op["behavior"] = json!("UNVERIFIED");
                    op["guarantees"] = json!(g);
                    true
                });
            }
            d["public_site"] = json!(public && visible);
            return;
        }
        let code = match d["code"].as_str() {
            Some("PANIC") => "PANIC",
            Some("ALLOC") => "ALLOC",
            _ => return,
        };
        d["available_operations"] = json!([]);
        d["operations_status"] = json!("complete");
        d["edit_policy"] = json!("public_operations_only");
        if w["scope"] != id || w["target"].is_null() {
            return;
        }
        d["public_site"] = json!(public);
        d["site"] = json!({"scope":id,"kind":"direct_call","file":w["file"],"start":w["start"],
            "end":w["end"],"callee_end":w["callee_end"]});
        if policy.is_null() {
            return;
        }
        let Ok(rows) = serde_json::from_value::<Vec<Relation>>(policy.clone()) else {
            d["operations_status"] = json!("incomplete");
            return;
        };
        let mut choices = BTreeMap::new();
        let mut seen = BTreeSet::new();
        for row in rows {
            if w["target"] == row.from && !seen.insert(row.to.clone()) {
                d["operations_status"] = json!("incomplete");
                return;
            }
            if w["target"] != row.from || failed.contains_key(&row.to) {
                continue;
            }
            let Some(ev) = proofs.get(&row.to) else {
                continue;
            };
            if ev.visited.iter().any(|s| failed.contains_key(s)) {
                continue;
            }
            if let Some(choice) = self.replacement(root, &w, &row, code, ev) {
                choices.insert(row.to, choice);
            }
        }
        d["available_operations"] = json!(choices.into_values().collect::<Vec<_>>());
    }
}
