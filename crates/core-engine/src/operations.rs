//! Only publish operations whose independent root has passed in this snapshot.
//! Cargo performs final call-site rechecking in a throwaway workspace.
use super::*;
use syn::{FnArg, Pat, Type, Visibility};

pub(super) fn param(p: &FnArg) -> Option<(String, &Type)> {
    let FnArg::Typed(t) = p else { return None };
    let Pat::Ident(i) = &*t.pat else { return None };
    Some((i.ident.to_string(), &t.ty))
}
impl Index {
    pub(super) fn ty_key(&self, f: &Function, t: &Type) -> Option<String> {
        match t {
            Type::Reference(r) => Some(format!(
                "&{}{}",
                if r.mutability.is_some() { "mut " } else { "" },
                self.ty_key(f, &r.elem)?
            )),
            Type::Slice(s) => Some(format!("[{}]", self.ty_key(f, &s.elem)?)),
            Type::Path(p) if p.qself.is_none() => {
                if let Some(i) = p
                    .path
                    .get_ident()
                    .filter(|i| core_spec::scalar(&i.to_string()))
                {
                    return Some(i.to_string());
                }
                self.resolve(&f.module, &p.path).ok()
            }
            _ => None,
        }
    }
    pub(super) fn public_path(&self, site: &Function, key: &str) -> Option<String> {
        if self
            .private_modules
            .iter()
            .any(|m| key.strip_prefix(m).is_some_and(|s| s.starts_with("::")))
        {
            return None;
        }
        let (unit, tail) = key.split_once("::")?;
        let caller = site.module.split("::").next()?;
        let base = if unit == caller {
            "crate".into()
        } else {
            let mut choices = self.units[caller]
                .deps
                .iter()
                .filter(|(_, v)| v.as_str() == unit);
            let alias = choices.next()?.0;
            if choices.next().is_some() {
                return None;
            }
            format!("::{alias}")
        };
        let path = format!("{base}::{tail}");
        let parsed = syn::parse_str(&path).ok()?;
        (self.resolve(&site.module, &parsed).ok()?.as_str() == key).then_some(path)
    }
    fn operation(&self, w: &Value, code: &str, ev: &proof::Evidence) -> Option<Value> {
        let here = w["scope"].as_str()?;
        let site = self.functions.get(here)?;
        let op = &self.functions[code];
        if ev.visited.contains(here) || !matches!(op.body.vis, Visibility::Public(_)) {
            return None;
        }
        match &op.body.sig.output {
            syn::ReturnType::Default => (),
            syn::ReturnType::Type(_, ty) if matches!(&**ty,Type::Tuple(t) if t.elems.is_empty()) => {
            }
            _ => return None,
        }
        let call_path = self.public_path(site, code)?;
        let c = op.contract.as_ref()?;
        if c.consume.len() != 1 || ev.exits.len() != 1 || !ev.exits.contains("normal") {
            return None;
        }
        let target = c.consume.first()?;
        let states = ev.terminals.get(target)?;
        if states.len() != 1 {
            return None;
        }
        let ty = w["ty"].as_str()?;
        let res = self.resources.get(ty)?;
        if w["state"] != res.spec.initial || !res.spec.terminals.contains(states.first()?) {
            return None;
        }
        let mut args = vec![];
        for p in &op.body.sig.inputs {
            let (name, t) = param(p)?;
            let id = self.ty_key(op, t)?;
            if &name == target {
                if id != ty {
                    return None;
                }
                args.push(w["binding"].as_str()?.to_string());
            } else {
                let mut choices = w["live"].as_array()?.iter().filter_map(|i| {
                    let (key, t) = param(site.body.sig.inputs.iter().nth(i.as_u64()? as usize)?)?;
                    (self.ty_key(site, t)? == id).then_some(key)
                });
                let key = choices.next()?;
                if choices.next().is_some() || args.contains(&key) {
                    return None;
                }
                args.push(key);
            }
        }
        Some(
            json!({"symbol":code,"call_path":call_path,"arguments":args,"consumes":[w["binding"]],
       "establishes":[{"resource":w["binding"],"terminal":states.first()?}]}),
        )
    }
    pub(super) fn suggest(
        &self,
        d: &mut Value,
        proofs: &BTreeMap<String, proof::Evidence>,
        failed: &BTreeMap<String, Vec<Value>>,
    ) {
        let w = d
            .as_object_mut()
            .unwrap()
            .remove("_witness")
            .unwrap_or_default();
        d["available_operations"] = json!([]);
        d["edit_policy"] = json!("public_operations_only");
        d["operations_status"] = json!("unavailable");
        if w.is_null() || w["kind"] == "try" {
            return;
        }
        d["resource"] = json!({"type":w["ty"],"binding":w["binding"]});
        d["site"] =
            json!({"file":w["file"],"kind":w["kind"],"scope":w["scope"],"start":w["start"]});
        let Some(root) = d["symbol"]
            .as_str()
            .and_then(|id| self.functions.get(id))
            .and_then(|f| f.contract.as_ref())
        else {
            return;
        };
        let mut choices = vec![];
        for (id, ev) in proofs {
            if ev.visited.iter().any(|f| failed.contains_key(f)) || failed.contains_key(id) {
                continue;
            }
            if let Some(c) = self.functions[id].contract.as_ref() {
                if (root.no_alloc && !c.no_alloc) || (root.no_panic && !c.no_panic) {
                    continue;
                }
                if let Some(choice) = self.operation(&w, id, ev) {
                    choices.push(choice)
                }
            }
        }
        d["operations_status"] = json!("complete");
        d["available_operations"] = json!(choices);
    }
}
