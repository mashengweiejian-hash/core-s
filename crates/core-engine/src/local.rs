//! v0.5 records a closed set of peripheral declarations. They reserve names
//! like normal items, but are never candidates for a proof or a relay.
use super::*;
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
    Item, PathArguments, Type,
};

#[derive(Default)]
pub(super) struct Local {
    pub no_std: BTreeSet<String>,
    pub types: BTreeSet<String>,
    pub skipped: BTreeSet<String>,
    pub blocked: BTreeMap<String, &'static str>,
}
impl Index {
    pub(super) fn is_core_only(&self, module: &str) -> bool {
        self.local
            .no_std
            .contains(module.split("::").next().unwrap())
    }
    pub(super) fn classify_item(
        &mut self,
        module: &str,
        file: &str,
        item: &Item,
        id: Option<&syn::Ident>,
        r: &mut Report,
    ) {
        let inspected = audit::inspect(item);
        if inspected.unsafe_inventory {
            r.issue(
                "UNKNOWN",
                "INCOMPLETE_INVENTORY",
                module,
                location(file, item.span()),
                &[],
            );
        }
        if let Some(id) = id {
            let key = format!("{module}::{id}");
            if matches!(item, Item::Struct(_) | Item::Enum(_)) {
                self.local.types.insert(key.clone());
            }
        }
        // Nested functions have no module-level identity and cannot be roots.
        for _ in 0..inspected.nested {
            let n = self.local.skipped.len();
            self.local.skipped.insert(format!("{module}::<local:{n}>"));
        }
    }
    pub(super) fn hide_type(&mut self, key: String, reason: &'static str) {
        self.local.blocked.insert(key.clone(), reason);
        self.peripheral.insert(key);
    }

    // No blanket impl, primitive receiver, SDK resource or foreign receiver.
    // Drop/Copy checks for resources still belong to validate_declarations.
    pub(super) fn peripheral_impl(&mut self, module: &str, i: &syn::ItemImpl) -> bool {
        let Type::Path(t) = i.self_ty.as_ref() else {
            return false;
        };
        if t.qself.is_some() || i.unsafety.is_some() || i.defaultness.is_some() {
            return false;
        }
        let mut p = t.path.clone();
        p.segments.last_mut().unwrap().arguments = PathArguments::None;
        let Ok(id) = self.resolve(module, &p) else {
            return false;
        };
        if !self.local.types.contains(&id) || self.resources.contains_key(&id) {
            return false;
        }
        let mut n = self.local.skipped.len();
        for member in &i.items {
            if let syn::ImplItem::Fn(f) = member {
                self.local
                    .skipped
                    .insert(format!("{id}::<impl:{n}>::{}", f.sig.ident));
                n += 1;
            }
        }
        self.hide_type(id, "UNMODELED_TYPE_OR_DROP");
        true
    }
    pub(super) fn local_guard(&self, f: &Function) -> Option<&'static str> {
        let mut v = Uses {
            index: self,
            module: &f.module,
            why: None,
        };
        v.visit_signature(&f.body.sig);
        v.visit_block(&f.body.block);
        v.why
    }
}

struct Uses<'a> {
    index: &'a Index,
    module: &'a str,
    why: Option<&'static str>,
}
impl Uses<'_> {
    fn inspect(&mut self, p: &syn::Path) {
        let Ok(id) = self.index.resolve(self.module, p) else {
            return;
        };
        let mut key = id.as_str();
        loop {
            if let Some(why) = self.index.local.blocked.get(key) {
                self.why.get_or_insert(why);
                break;
            }
            if self.index.peripheral.contains(key) {
                self.why.get_or_insert("UNMODELED_TYPE_OR_DROP");
                break;
            }
            let Some((ancestor, _)) = key.rsplit_once("::") else {
                break;
            };
            key = ancestor;
        }
    }
}
impl<'a> Visit<'a> for Uses<'_> {
    fn visit_path(&mut self, path: &'a syn::Path) {
        if self.index.is_core_only(self.module)
            && path.segments.first().is_some_and(|s| {
                matches!(s.ident.to_string().trim_start_matches("r#"), "std" | "Box")
            })
        {
            self.why = Some("NO_STD_PATH");
        }
        let mut simple = path.clone();
        for s in &mut simple.segments {
            s.arguments = PathArguments::None;
        }
        self.inspect(&simple);
        visit::visit_path(self, path);
    }
    fn visit_pat_ident(&mut self, b: &'a syn::PatIdent) {
        self.inspect(&b.ident.clone().into());
        visit::visit_pat_ident(self, b)
    }
}
