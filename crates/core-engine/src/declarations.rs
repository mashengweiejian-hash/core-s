use super::*;
use syn::{spanned::Spanned, ImplItem, Type};

pub(super) struct Resource {
    pub spec: core_spec::Resource,
    pub file: String,
    pub module: String,
    pub fields: syn::Fields,
    pub enum_id: String,
}

impl Index {
    pub(super) fn validate_declarations(&mut self, r: &mut Report) {
        if self.rules.supports_v5() {
            self.classify_receivers();
            let all = std::mem::take(&mut self.impls);
            self.impls = all
                .into_iter()
                .filter(|(m, file, i)| !self.peripheral_impl(m, file, i))
                .collect();
        }
        for id in self.resources.keys().cloned().collect::<Vec<_>>() {
            let res = &self.resources[&id];
            let at = location(&res.file, res.fields.span());
            let mut state = None;
            for f in &res.fields {
                let Type::Path(t) = &f.ty else {
                    r.issue("UNKNOWN", "RESOURCE_FIELD", &id, at.clone(), &[]);
                    continue;
                };
                if f.ident.as_ref().is_some_and(|i| i == &res.spec.state) {
                    state = self.resolve(&res.module, &t.path).ok();
                } else if !t
                    .path
                    .get_ident()
                    .is_some_and(|s| core_spec::scalar(&s.to_string()))
                {
                    r.issue("UNKNOWN", "NESTED_RESOURCE_FIELD", &id, at.clone(), &[]);
                }
            }
            let Some((key, tags)) = state.and_then(|k| self.enums.get(&k).map(|t| (k, t))) else {
                r.issue("UNKNOWN", "UNRESOLVED_STATE_ENUM", &id, at, &[]);
                continue;
            };
            // Resource state is a tag, never a second owner or a hidden destructor.
            if self.peripheral.contains(&key)
                || self
                    .local
                    .layouts
                    .get(&key)
                    .is_some_and(|layout| layout.managed)
            {
                r.issue("UNKNOWN", "UNRESOLVED_STATE_ENUM", &id, at, &[]);
                continue;
            }
            if !tags.contains(&res.spec.initial) || !res.spec.terminals.is_subset(tags) {
                r.issue("CONTRACT", "UNDECLARED_VARIANT", &id, at, &[]);
                continue;
            }
            self.resources.get_mut(&id).unwrap().enum_id = key;
        }
        for (module, file, i) in &self.impls {
            let at = location(file, i.span());
            if let (Some((None, tr, _)), Type::Path(t)) = (&i.trait_, i.self_ty.as_ref()) {
                let mut parts: Vec<_> = tr.segments.iter().map(|s| s.ident.to_string()).collect();
                if parts.len() == 1 {
                    if let Some(target) = self.scopes[module].aliases.get(&parts[0]) {
                        parts = target.clone();
                    }
                }
                let path = if self.rules.supports_v6() {
                    self.trait_spelling(module, tr).unwrap_or_default()
                } else {
                    parts.join("::")
                };
                if let Some(id) = self.impl_target(module, &t.path) {
                    if !self.rules.supports_v6()
                        && self.mixed.is_some()
                        && !self.resources.contains_key(&id)
                        && matches!(
                            path.trim_start_matches("::"),
                            "Drop" | "std::ops::Drop" | "core::ops::Drop"
                        )
                        && i.items.len() == 1
                        && i.generics.params.is_empty()
                    {
                        if let ImplItem::Fn(m) = &i.items[0] {
                            if m.sig.ident == "drop"
                                && m.attrs.is_empty()
                                && crate::inventory::plain_block(&m.block)
                            {
                                self.peripheral.insert(id.clone());
                                self.peripheral.insert(format!("{id}::<Drop>"));
                                continue;
                            }
                        }
                    }
                    if self.resources.contains_key(&id) {
                        match path.trim_start_matches("::") {
                            "Copy" | "Clone" | "std::marker::Copy" | "std::clone::Clone"
                            | "core::marker::Copy" | "core::clone::Clone" => {
                                r.issue("RESOURCE_COPY", "Copy/Clone implementation", &id, at, &[]);
                                continue;
                            }
                            "Drop" | "std::ops::Drop" | "core::ops::Drop"
                                if self.rules.supports_v6() =>
                            {
                                if !self.drops.contains_key(&id)
                                    && id.split("::").next() == module.split("::").next()
                                {
                                    if let Some(body) = layout::drop_function(module, file, i) {
                                        self.drops.insert(id, body);
                                        continue;
                                    }
                                }
                            }
                            "Drop" | "std::ops::Drop" | "core::ops::Drop"
                                if i.items.len() == 1 && i.generics.params.is_empty() =>
                            {
                                if let ImplItem::Fn(m) = &i.items[0] {
                                    if m.sig.ident == "drop"
                                        && m.attrs.is_empty()
                                        && m.sig.inputs.len() == 1
                                    {
                                        let body = syn::ItemFn {
                                            attrs: vec![],
                                            vis: m.vis.clone(),
                                            sig: m.sig.clone(),
                                            block: Box::new(m.block.clone()),
                                        };
                                        self.drops.insert(
                                            id,
                                            Function {
                                                module: module.clone(),
                                                file: file.clone(),
                                                body,
                                                contract: None,
                                            },
                                        );
                                        continue;
                                    }
                                }
                            }
                            _ => {}
                        }
                    }
                }
            }
            r.issue("UNKNOWN", "UNSUPPORTED_IMPL", module, at, &[]);
        }
    }
}
