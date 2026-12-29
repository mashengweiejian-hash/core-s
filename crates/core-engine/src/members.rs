//! Resolve feature-dependent members before layout, audit and dispatch.
//! Bind only to the concrete methods admitted by the existing receiver pass.
use super::*;
use syn::{ImplItem, Item};

pub(super) struct Pending {
    pub module: String,
    pub ty: syn::Path,
    pub method: String,
    pub contract: core_spec::Contract,
    pub at: Value,
}

fn enabled(attrs: &mut Vec<syn::Attribute>, features: &BTreeSet<String>) -> Option<bool> {
    let mut present = true;
    for attr in attrs.iter().filter(|a| a.path().is_ident("cfg")) {
        let condition = attr.parse_args::<syn::Meta>().ok()?;
        present &= super::index::active(&condition, features)?;
    }
    attrs.retain(|a| !a.path().is_ident("cfg"));
    Some(present)
}

impl Index {
    pub(super) fn prepare_members(
        &mut self,
        module: &str,
        file: &str,
        unit: &str,
        item: &mut Item,
    ) -> Option<()> {
        let features = &self.units[unit].features;
        match item {
            Item::Struct(s) => {
                let fields = match &mut s.fields {
                    syn::Fields::Named(f) => &mut f.named,
                    syn::Fields::Unnamed(f) => &mut f.unnamed,
                    _ => return Some(()),
                };
                for mut field in std::mem::take(fields) {
                    if enabled(&mut field.attrs, features)? {
                        fields.push(field);
                    }
                }
            }
            Item::Impl(i) if i.trait_.is_none() => {
                let mut pending = Vec::new();
                for mut member in std::mem::take(&mut i.items) {
                    if let ImplItem::Fn(m) = &mut member {
                        if !enabled(&mut m.attrs, features)? {
                            continue;
                        }
                        super::index::contracts(&mut m.attrs, features)?;
                        if let Some(pos) = m.attrs.iter().position(core_spec::is_contract) {
                            let syn::Type::Path(owner) = i.self_ty.as_ref() else {
                                return None;
                            };
                            if !self.units[unit].contract_macro
                                || i.unsafety.is_some()
                                || owner.qself.is_some()
                                || !i.generics.params.is_empty()
                                || i.generics.where_clause.is_some()
                                || !m.sig.generics.params.is_empty()
                                || m.sig.generics.where_clause.is_some()
                                || owner.path.segments.iter().any(|s| !s.arguments.is_none())
                            {
                                return None;
                            }
                            let attr = m.attrs.remove(pos);
                            let body = Item::Fn(syn::ItemFn {
                                attrs: m.attrs.clone(),
                                vis: m.vis.clone(),
                                sig: m.sig.clone(),
                                block: Box::new(m.block.clone()),
                            });
                            let contract = core_spec::from_source(&attr, &body).ok()?;
                            pending.push(Pending {
                                module: module.into(),
                                ty: owner.path.clone(),
                                method: m.sig.ident.to_string(),
                                contract,
                                at: location(file, m.sig.ident.span()),
                            });
                        }
                    }
                    i.items.push(member);
                }
                self.pending_methods.extend(pending);
            }
            _ => {}
        }
        Some(())
    }

    pub(super) fn bind_methods(&mut self, report: &mut Report) {
        for p in std::mem::take(&mut self.pending_methods) {
            if let Some(owner) = self.impl_target(&p.module, &p.ty) {
                let id = format!("{owner}::{}", p.method);
                if self.local.methods.get(&id) == Some(&owner) {
                    if let Some(f) = self.functions.get_mut(&id) {
                        if f.contract.is_none() && f.module == p.module {
                            f.contract = Some(p.contract);
                            continue;
                        }
                    }
                }
            }
            report.issue("UNKNOWN", "INCOMPLETE_INVENTORY", &p.module, p.at, &[]);
        }
    }
}
