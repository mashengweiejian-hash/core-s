//! Expand only closed local aliases. Each hop uses its declaration's scope.
//! The original syntax and imports stay in the layout fingerprint.
use super::*;
use syn::{Expr, Lit, Type};

impl Index {
    pub(super) fn bind_aliases(&mut self) {
        if self.rules.supports_v6() {
            self.resolve_dimensions();
        }
        for (id, (module, ty)) in &self.local.aliases {
            if self.closed_type(module, ty, 0).is_some() {
                self.local.blocked.remove(id);
                self.peripheral.remove(id);
            }
        }
    }
    pub(super) fn expand_type(&self, module: &str, ty: &Type) -> Option<Type> {
        if self.local.aliases.is_empty() && !self.rules.supports_v6() {
            return None;
        }
        self.closed_type(module, ty, 0)
    }
    // Constants used by closed array aliases are evaluated as usize in
    // their defining module. Only a previous pass may supply a dependency.
    fn resolve_dimensions(&mut self) {
        for _ in 0..32 {
            let ready: Vec<_> = self.local.pending.iter().filter_map(|(module, _, c)| {
                if !matches!(&*c.ty, Type::Path(t) if t.qself.is_none() && t.path.is_ident("usize")) {
                    return None;
                }
                let name = format!("{module}::{}", c.ident);
                if self.constants.contains_key(&name) {
                    return None;
                }
                Some((name, self.dimension(module, &c.expr, 0)?))
            }).collect();
            if ready.is_empty() {
                break;
            }
            for (id, value) in ready {
                self.local.blocked.remove(&id);
                self.constants.insert(id, ("usize".into(), value as i128));
            }
        }
    }

    fn dimension(&self, module: &str, e: &Expr, depth: u8) -> Option<usize> {
        if depth >= 32 {
            return None;
        }
        let sub = |x| self.dimension(module, x, depth + 1);
        match e {
            Expr::Lit(l) if l.attrs.is_empty() => {
                let Lit::Int(n) = &l.lit else { return None };
                matches!(n.suffix(), "" | "usize").then(|| n.base10_parse().ok())?
            }
            Expr::Path(p) if p.qself.is_none() && p.attrs.is_empty() => {
                let key = self.resolve(module, &p.path).ok()?;
                if key.split("::").next() != module.split("::").next() {
                    return None;
                }
                let (ty, n) = self.constants.get(&key)?;
                (ty == "usize").then(|| usize::try_from(*n).ok())?
            }
            Expr::Paren(p) if p.attrs.is_empty() => sub(&p.expr),
            Expr::Binary(b) if b.attrs.is_empty() => {
                let x = sub(&b.left)?;
                let y = sub(&b.right)?;
                match b.op {
                    syn::BinOp::Add(_) => x.checked_add(y),
                    syn::BinOp::Sub(_) => x.checked_sub(y),
                    syn::BinOp::Mul(_) => x.checked_mul(y),
                    _ => None,
                }
            }
            _ => None,
        }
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
            Type::Reference(t) if t.mutability.is_none() || self.rules.supports_v6() => {
                let mut r = t.clone();
                *r.elem = self.closed_type(module, &t.elem, depth + 1)?;
                Some(Type::Reference(r))
            }
            Type::Array(a)
                if self.rules.supports_v6()
                    || matches!(&a.len,Expr::Lit(l) if matches!(l.lit,Lit::Int(_))) =>
            {
                let mut r = a.clone();
                if self.rules.supports_v6() {
                    let n = self.dimension(module, &a.len, 0)?;
                    r.len = syn::parse_quote!(#n);
                }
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
