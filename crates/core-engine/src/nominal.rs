//! Preserve the scalar-only v0.5 model. Delay v0.6 layouts until all imports resolve.
//! Classify all trait impls first, independently of item order.
use super::*;
use syn::{Fields, PathArguments, Type};
impl Index {
    pub(super) fn nominal_enum(&mut self, module: &str, e: &syn::ItemEnum) {
        let id = format!("{module}::{}", e.ident);
        if self.rules == Rules::V06 {
            // Imports can refer to variants before we know their field effects.
            // A rejected declaration loses these tags at check_inventory.
            self.enums.insert(
                id.clone(),
                e.variants.iter().map(|v| v.ident.to_string()).collect(),
            );
            self.local
                .declarations
                .insert(id, layout::Declaration::Enum(e.clone()));
            return;
        }
        let simple = e.variants.iter().all(|v| {
            v.fields.is_empty() && v.discriminant.as_ref().is_none_or(|(_,expr)|{
                matches!(expr,syn::Expr::Lit(l) if matches!(l.lit,syn::Lit::Int(_)))
            })
        });
        if simple && e.generics.params.is_empty() && e.generics.where_clause.is_none() {
            self.local.blocked.remove(&id);
            self.peripheral.remove(&id);
            self.local.plain.insert(id.clone());
            self.enums
                .insert(id, e.variants.iter().map(|v| v.ident.to_string()).collect());
        } else {
            self.hide_type(id, "UNMODELED_TYPE_OR_DROP");
        }
    }

    pub(super) fn nominal_struct(&mut self, module: &str, s: &syn::ItemStruct) {
        let id = format!("{module}::{}", s.ident);
        if self.rules == Rules::V06 {
            self.local
                .declarations
                .insert(id, layout::Declaration::Struct(s.clone()));
            return;
        }
        let scalar = s.fields.iter().all(|f| {
            let Type::Path(t) = &f.ty else { return false };
            t.qself.is_none()
                && t.path
                    .get_ident()
                    .is_some_and(|i| core_spec::scalar(&i.to_string()))
        });
        let heap = s.fields.iter().any(|f| {
            let Type::Path(t) = &f.ty else { return false };
            t.path.segments.last().is_some_and(|n| {
                matches!(
                    n.ident.to_string().as_str(),
                    "String" | "Vec" | "Box" | "PathBuf" | "OsString"
                )
            })
        });
        let derived = s
            .attrs
            .iter()
            .filter(|a| a.path().is_ident("derive"))
            .all(audit::data_attr);
        if scalar
            && derived
            && s.generics.params.is_empty()
            && s.generics.where_clause.is_none()
            && !matches!(s.fields, Fields::Unnamed(_))
        {
            self.local.blocked.remove(&id);
            self.peripheral.remove(&id);
            self.local.plain.insert(id);
        } else if heap {
            // Conservative reason only. These spellings never grant a summary.
            self.hide_type(id, "UNPROVEN_HEAP_DROP")
        }
    }
    pub(super) fn classify_receivers(&mut self) {
        if self.rules == Rules::V06 {
            self.bind_layouts();
            return;
        }
        for (module, _, i) in &self.impls {
            let Type::Path(p) = i.self_ty.as_ref() else {
                continue;
            };
            let mut path = p.path.clone();
            path.segments.last_mut().unwrap().arguments = PathArguments::None;
            let Ok(id) = self.resolve(module, &path) else {
                continue;
            };
            if !self.local.types.contains(&id) || self.resources.contains_key(&id) {
                continue;
            }
            if let Some((_, tr, _)) = &i.trait_ {
                self.local.plain.remove(&id);
                if tr.segments.last().is_some_and(|s| s.ident == "Drop") {
                    self.local.traits.insert(id, "CUSTOM_DROP");
                } else {
                    self.local
                        .traits
                        .entry(id)
                        .or_insert("UNMODELED_TRAIT_IMPL");
                }
            }
        }
    }
}
