//! Session-only views. No ledger serialized, no proof reuse for mixed workspaces.
use super::*;
use syn::visit::{self, Visit};

#[derive(Default)]
struct Explicit(bool);
impl<'a> Visit<'a> for Explicit {
    fn visit_item(&mut self, _: &'a syn::Item) {
        self.0 = true
    }
    fn visit_attribute(&mut self, a: &'a syn::Attribute) {
        if !a.path().is_ident("doc") {
            self.0 = true
        }
    }
    fn visit_macro(&mut self, m: &'a syn::Macro) {
        let t = m.tokens.to_string();
        if !m.path.get_ident().is_some_and(|id| {
            matches!(
                id.to_string().as_str(),
                "format"
                    | "println"
                    | "eprintln"
                    | "panic"
                    | "assert"
                    | "assert_eq"
                    | "vec"
                    | "unreachable"
            )
        }) || t.contains('#')
            || t.contains('!')
            || t.split_whitespace().any(|v| v == "fn")
        {
            self.0 = true
        }
    }
}
pub(super) fn plain_block(block: &syn::Block) -> bool {
    let mut v = Explicit::default();
    v.visit_block(block);
    !v.0
}
pub(super) fn enumerable(body: &syn::ItemFn) -> bool {
    let mut v = Explicit::default();
    v.visit_signature(&body.sig);
    v.visit_block(&body.block);
    !v.0
}
struct Opaque<'a>(&'a Index, &'a str, bool);
impl<'a> Visit<'a> for Opaque<'_> {
    fn visit_path(&mut self, p: &'a syn::Path) {
        if self
            .0
            .resolve(self.1, p)
            .is_ok_and(|id| self.0.peripheral.contains(&id))
        {
            self.2 = true
        }
        visit::visit_path(self, p);
    }
}
pub(super) fn touches_opaque(index: &Index, f: &Function) -> bool {
    if index.peripheral.is_empty() {
        return false;
    }
    let mut v = Opaque(index, &f.module, false);
    v.visit_item_fn(&f.body);
    v.2
}

impl Index {
    pub(super) fn serde_derive(&self, unit: &str, a: &syn::Attribute) -> bool {
        if !a.path().is_ident("derive")
            || !self.units[unit]
                .deps
                .get("serde")
                .is_some_and(|s| s == "@serde")
        {
            return false;
        }
        a.parse_args_with(
            syn::punctuated::Punctuated::<syn::Path, syn::Token![,]>::parse_terminated,
        )
        .is_ok_and(|paths| {
            !paths.is_empty()
                && paths.iter().all(|p| {
                    p.leading_colon.is_none()
                        && p.segments.len() == 2
                        && p.segments[0].ident == "serde"
                        && matches!(
                            p.segments[1].ident.to_string().as_str(),
                            "Serialize" | "Deserialize"
                        )
                })
        })
    }
    pub(super) fn check_inventory(&mut self, r: &mut Report) {
        for id in &self.peripheral {
            if self.resources.contains_key(id) {
                r.block("DERIVED_RESOURCE")
            }
            self.records.remove(id);
            self.enums.remove(id);
        }
    }
    pub(super) fn inventory(
        &self,
        rows: &mut Value,
        proofs: &BTreeMap<String, proof::Evidence>,
        failed: &BTreeMap<String, Vec<Value>>,
    ) -> Value {
        let mut support = BTreeSet::new();
        let mut skipped = self.local.skipped.clone();
        let mut verified = 0usize;
        let mut trusted = 0usize;
        let mut violations = 0usize;
        let mut unknown = 0usize;
        for (id, row) in rows.as_object_mut().unwrap() {
            let Some(ev) = proofs.get(id) else {
                if row["contexts"].as_array().is_some_and(|v| !v.is_empty()) {
                    support.insert(id.clone());
                } else {
                    skipped.insert(id.clone());
                }
                row["inferred"] = Value::Null;
                continue;
            };
            let mut deps = BTreeMap::new();
            let mut unresolved = BTreeSet::new();
            for site in ev.sites.values() {
                let Some(key) = site["id"].as_str() else {
                    unresolved.insert(site["target"].as_str().unwrap().to_owned());
                    continue;
                };
                let item = deps.entry(key).or_insert_with(|| {
                    json!({
                    "id":key,"version":site["version"],"digest":site["digest"],
                    "requires":["no_alloc","no_panic"],"reason":null,"sites":[]})
                });
                if let Some(guard) = site.get("guard") {
                    item["guard"] = guard.clone();
                }
                if !site["reason"].is_null() {
                    item["reason"] = site["reason"].clone()
                }
                let mut point = json!({"path":site["path"],"span":site["span"],"callers":site["callers"],"reason":site["reason"]});
                if let Some(event) = site.get("operation") {
                    point["operation"] = event.clone();
                }
                item["sites"].as_array_mut().unwrap().push(point);
            }
            let state = if let Some(issues) = failed.get(id) {
                if issues.iter().any(|v| v["severity"] == "error") {
                    violations += 1;
                    "violation"
                } else {
                    unknown += 1;
                    "unknown"
                }
            } else if !unresolved.is_empty() || deps.values().any(|v| !v["reason"].is_null()) {
                unknown += 1;
                "unknown"
            } else if !deps.is_empty() {
                trusted += 1;
                "trusted_boundary"
            } else {
                verified += 1;
                "verified"
            };
            row["evidence"] = json!(state);
            if self.rules == Rules::V08 {
                row["grade"] = json!(match state {
                    "verified" => "PROVED (V)",
                    "trusted_boundary" => "TRUSTED (T)",
                    "violation" => "REJECT (F)",
                    _ => "UNKNOWN (U)",
                });
                row["reasons"] = json!(failed
                    .get(id)
                    .into_iter()
                    .flatten()
                    .map(|v| json!({
                        "code":v["code"],"reason":v["reason"],"path":v["path"]
                    }))
                    .collect::<Vec<_>>());
            }
            row["boundaries"] = json!(deps.into_values().collect::<Vec<_>>());
            row["unresolved"] = json!(unresolved);
            row["footprint"] = json!(ev.visited);
            if state != "verified" {
                row["inferred"] = Value::Null;
                row["exits"] = Value::Null;
                row["relay"] = Value::Null;
            }
        }
        for name in self.peripheral.iter().filter(|id| id.ends_with("::<Drop>")) {
            skipped.insert(name.clone());
        }
        let roots = proofs.len();
        let count = roots + skipped.len() + support.len();
        let ratio = |n: usize| match n {
            0 => None,
            _ => Some(verified as f64 / n as f64),
        };
        json!({"support":support,"skipped":skipped,"generated":self.generated,
            "coverage":{"complete":true,"N":count,"R":roots,"V":verified,"T":trusted,"U":unknown,"F":violations,
            "support":support.len(),"skipped":skipped.len(),"generated":self.generated.len(),
            "V_over_R":ratio(roots),"V_over_N":ratio(count)}})
    }
}
