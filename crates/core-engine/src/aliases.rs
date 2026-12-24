//! Expand only closed local aliases. Each hop uses its declaration's scope.
//! The original syntax and imports stay in the layout fingerprint.
use super::*;
use syn::{Expr, Lit, Type};

impl Index {
    pub(super) fn bind_aliases(&mut self) {
        for (id, (module, ty)) in &self.local.aliases {
            if self.closed_type(module, ty, 0).is_some() {
                self.local.blocked.remove(id);
                self.peripheral.remove(id);
            }
        }
    }
    pub(super) fn expand_type(&self, module: &str, ty: &Type) -> Option<Type> {
        if self.local.aliases.is_empty() {
            return None;
        }
        self.closed_type(module, ty, 0)
    }
    fn closed_type(&self, module: &str, ty: &Type, depth: u8) -> Option<Type> {
        if depth >= 32 {
            return None;
        }
        match ty {
            Type::Path(t) if t.qself.is_none() => {
                if t.path
                    .get_ident()
                    .is_some_and(|i| core_spec::scalar(&i.to_string()) || i == "str")
                {
                    return Some(ty.clone());
                }
                let id = self.resolve(module, &t.path).ok()?;
                let (scope, inner) = self.local.aliases.get(&id)?;
                if module.split("::").next() != scope.split("::").next() {
                    return None;
                }
                self.closed_type(scope, inner, depth + 1)
            }
            Type::Reference(t) if t.mutability.is_none() => {
                let mut r = t.clone();
                *r.elem = self.closed_type(module, &t.elem, depth + 1)?;
                Some(Type::Reference(r))
            }
            Type::Array(a) if matches!(&a.len,Expr::Lit(l) if matches!(l.lit,Lit::Int(_))) => {
                let mut r = a.clone();
                *r.elem = self.closed_type(module, &a.elem, depth + 1)?;
                Some(Type::Array(r))
            }
            Type::Slice(t) => {
                let mut r = t.clone();
                *r.elem = self.closed_type(module, &t.elem, depth + 1)?;
                Some(Type::Slice(r))
            }
            _ => None,
        }
    }
}
