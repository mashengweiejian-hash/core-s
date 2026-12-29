//! Preserve the scalar-only model. Delay layouts until all imports resolve.
//! Classify all trait impls first, independently of item order.
use super::*;
impl Index {
    pub(super) fn nominal_enum(&mut self, module: &str, e: &syn::ItemEnum) {
        let id = format!("{module}::{}", e.ident);
        // Imports can refer to variants before we know their field effects.
        // A rejected declaration loses these tags at check_inventory.
        self.enums.insert(
            id.clone(),
            e.variants.iter().map(|v| v.ident.to_string()).collect(),
        );
        self.local
            .declarations
            .insert(id, layout::Declaration::Enum(e.clone()));
    }

    pub(super) fn nominal_struct(&mut self, module: &str, s: &syn::ItemStruct) {
        let id = format!("{module}::{}", s.ident);
        self.local
            .declarations
            .insert(id, layout::Declaration::Struct(s.clone()));
    }
    pub(super) fn classify_receivers(&mut self) {
        self.bind_layouts();
    }
}
