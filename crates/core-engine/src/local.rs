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
    pub declarations: BTreeMap<String, layout::Declaration>,
    pub layouts: BTreeMap<String, layout::Layout>,
    pub plain: BTreeSet<String>,
    pub methods: BTreeMap<String, String>,
    pub traits: BTreeMap<String, &'static str>,
    pub pending: Vec<(String, String, syn::ItemConst)>,
    pub texts: BTreeMap<String, String>,
    pub floats: BTreeMap<String, walk::floats::Float>,
    pub aliases: BTreeMap<String, (String, Type)>,
    pub no_std: BTreeSet<String>,
    pub types: BTreeSet<String>,
    pub skipped: BTreeSet<String>,
    raw_effects: BTreeSet<String>,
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
        let inspected = audit::inspect(item, self.rules);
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
            if inspected.inline_asm {
                self.local.raw_effects.insert(key.clone());
            }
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
    pub(super) fn peripheral_impl(&mut self, module: &str, file: &str, i: &syn::ItemImpl) -> bool {
        let Type::Path(t) = i.self_ty.as_ref() else {
            return false;
        };
        if t.qself.is_some() || i.unsafety.is_some() || i.defaultness.is_some() {
            return false;
        }
        if self.rules.supports_v6()
            && i.generics
                .type_params()
                .any(|param| t.path.is_ident(&param.ident))
        {
            // A blanket receiver can shadow a concrete item with the same spelling.
            return false;
        }
        let mut p = t.path.clone();
        p.segments.last_mut().unwrap().arguments = PathArguments::None;
        let Some(id) = self.impl_target(module, &p) else {
            return false;
        };
        if !self.local.types.contains(&id) || self.resources.contains_key(&id) {
            return false;
        }
        if self.rules.supports_v6() && i.trait_.is_some() && !self.local.traits.contains_key(&id) {
            let trait_id = i
                .trait_
                .as_ref()
                .and_then(|(_, path, _)| self.trait_spelling(module, path));
            match trait_id.as_deref() {
                Some("Drop" | "std::ops::Drop" | "core::ops::Drop")
                    if self.drops.contains_key(&id) =>
                {
                    return true
                }
                // Default::default has no receiver, so it is not a dot-call candidate.
                Some("Default" | "std::default::Default" | "core::default::Default") => {
                    self.skip_members(&id, module, i);
                    return true;
                }
                _ => {}
            }
            if self.local.plain.contains(&id) && self.register_impl(&id, module, file, i) {
                return true;
            }
            self.skip_members(&id, module, i);
            return true;
        }
        if self.local.plain.contains(&id)
            && i.trait_.is_none()
            && i.generics.params.is_empty()
            && i.generics.where_clause.is_none()
        {
            for member in &i.items {
                if let syn::ImplItem::Fn(m) = member {
                    let key = format!("{id}::{}", m.sig.ident);
                    let method = Function {
                        module: module.into(),
                        file: file.into(),
                        contract: None,
                        body: syn::ItemFn {
                            attrs: m.attrs.clone(),
                            vis: m.vis.clone(),
                            sig: m.sig.clone(),
                            block: Box::new(m.block.clone()),
                        },
                    };
                    self.local.methods.insert(key.clone(), id.clone());
                    self.functions.insert(key, method);
                }
            }
            return true;
        }
        self.skip_members(&id, module, i);
        let reason = self
            .local
            .traits
            .get(&id)
            .or(self.local.blocked.get(&id))
            .copied()
            .unwrap_or("UNMODELED_TYPE_OR_DROP");
        self.hide_type(id, reason);
        true
    }
    fn skip_members(&mut self, id: &str, module: &str, i: &syn::ItemImpl) {
        let mut n = self.local.skipped.len();
        for member in &i.items {
            if let syn::ImplItem::Fn(f) = member {
                if self.rules.supports_v6()
                    && i.trait_
                        .as_ref()
                        .and_then(|(_, path, _)| self.trait_spelling(module, path))
                        .is_some_and(|tr| {
                            self.functions
                                .contains_key(&format!("<{id} as {tr}>::{}", f.sig.ident))
                        })
                {
                    continue;
                }
                self.local
                    .skipped
                    .insert(format!("{id}::<impl:{n}>::{}", f.sig.ident));
                n += 1;
            }
        }
    }
    pub(super) fn local_guard(&self, f: &Function) -> Option<&'static str> {
        if !self.local.raw_effects.is_empty()
            && self
                .local
                .raw_effects
                .contains(&format!("{}::{}", f.module, f.body.sig.ident))
        {
            return Some("UNMODELED_ASM");
        }
        let mut v = Uses {
            index: self,
            module: &f.module,
            why: None,
        };
        v.visit_signature(&f.body.sig);
        v.why
    }
    pub(super) fn statement_guard(&self, f: &Function, s: &syn::Stmt) -> Option<&'static str> {
        let mut v = Uses {
            index: self,
            module: &f.module,
            why: None,
        };
        v.visit_stmt(s);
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
    // Declaration safety was checked at indexing. Check each arm's
    // opaque bindings only upon entry, without masking its siblings.
    fn visit_expr_if(&mut self, i: &'a syn::ExprIf) {
        self.visit_expr(&i.cond);
        if let Some((_, other)) = &i.else_branch {
            if !matches!(other.as_ref(), syn::Expr::Block(_)) {
                self.visit_expr(other);
            }
        }
    }
    fn visit_path(&mut self, path: &'a syn::Path) {
        if self.index.is_core_only(self.module)
            && path.segments.first().is_some_and(|s| {
                let raw = s.ident.to_string();
                let name = raw.trim_start_matches("r#");
                name == "std"
                    || (name == "Box"
                        && !(self.index.rules == Rules::V08
                            && self.index.alloc.contains_key(self.module)
                            && self.index.scopes[self.module].aliases.contains_key("Box")))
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
