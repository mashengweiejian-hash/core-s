//! Infer the residual before evaluating the operand. No user-defined From
//! implementation or deferred effect can be hidden behind this lookup.
use super::calls::{payload, plain_sum};
use super::*;
use syn::{FnArg, Pat};

fn error_ty(index: &Index, f: &Function, t: &Type) -> Option<String> {
    let Type::Path(p) = t else { return None };
    if index.rules.supports_v3() && plain_sum(index, f, &p.path, "Option").is_some() {
        return Some("::Option".into());
    }
    let args = plain_sum(index, f, &p.path, "Result")?;
    let ty = *args.get(1)?;
    payload(index, f, ty)
}
fn output(index: &Index, f: &Function) -> Option<String> {
    if let syn::ReturnType::Type(_, ty) = &f.body.sig.output {
        error_ty(index, f, ty)
    } else {
        None
    }
}

pub(super) enum Conversion {
    Identity,
    Widen(String, String),
}

fn width(t: &str) -> Option<(i128, i128)> {
    Num::named(t, "")?.range_width()
}

// rustc has already accepted the call. Only portable From pairs are
// admitted here (in particular no usize/u64 identity by host width).
fn conversion(src: &str, dst: &str) -> Option<Conversion> {
    if src == dst {
        return Some(Conversion::Identity);
    }
    let (a, b) = width(src)?;
    let (c, d) = width(dst)?;
    if matches!(src, "isize" | "usize") || a < c || b > d || (a, b) == (c, d) {
        return None;
    }
    match dst {
        "isize" if !matches!(src, "u8" | "i8" | "i16") => return None,
        "usize" if !matches!(src, "u8" | "u16") => return None,
        _ => {}
    }
    Some(Conversion::Widen(src.into(), dst.into()))
}

impl Conversion {
    pub(super) fn apply(self, v: Val, at: Span) -> Run {
        match (self, v) {
            (Self::Widen(src, dst), Val::Sum("Err", payload)) => {
                let Val::Int(n) = *payload else {
                    return unknown(at, "ERROR_CONVERSION");
                };
                let Some((lo, hi)) = width(&src) else {
                    return unknown(at, "ERROR_CONVERSION");
                };
                if n.low < lo
                    || n.high > hi
                    || n.range_width().is_some_and(|bounds| bounds != (lo, hi))
                {
                    return unknown(at, "ERROR_CONVERSION");
                }
                Ok(Val::sum("Err", Val::Int(n.typed(&dst))))
            }
            (_, v) => Ok(v),
        }
    }
}

impl Machine<'_> {
    fn parameter<'a>(&self, f: &'a Function, p: &syn::ExprPath) -> Option<&'a Type> {
        let key = p.path.get_ident()?;
        if self.s.locals[self.s.owner_floor..]
            .iter()
            .filter(|(s, _)| key == s)
            .count()
            != 1
        {
            return None;
        }
        f.body.sig.inputs.iter().find_map(|a| match a {
            FnArg::Typed(t) if matches!(t.pat.as_ref(),Pat::Ident(p) if &p.ident==key) => {
                Some(t.ty.as_ref())
            }
            _ => None,
        })
    }

    // Read only the result type here. The normal evaluator must still
    // execute eager producers and must only call lazy producers on None.
    fn produced_error(&self, f: &Function, p: &syn::ExprPath, argc: usize) -> Option<String> {
        if !self.program.rules.supports_v6()
            || p.qself.is_some()
            || p.path
                .get_ident()
                .is_some_and(|k| self.local(&k.to_string()).is_some())
        {
            return None;
        }
        let key = self.program.resolve(&f.module, &p.path).ok()?;
        let g = self.program.functions.get(&key)?;
        let sig = &g.body.sig;
        if sig.inputs.len() != argc
            || !sig.generics.params.is_empty()
            || sig.generics.where_clause.is_some()
            || sig.asyncness.is_some()
            || sig.unsafety.is_some()
            || sig.variadic.is_some()
            || sig.abi.is_some()
        {
            return None;
        }
        let syn::ReturnType::Type(_, t) = &sig.output else {
            return None;
        };
        payload(self.program, g, t)
    }

    fn error_value(&self, f: &Function, e: &Expr, dest: &str) -> Option<String> {
        match e {
            Expr::Paren(p) => self.error_value(f, &p.expr, dest),
            Expr::Call(c) => {
                let Expr::Path(p) = &*c.func else { return None };
                self.produced_error(f, p, c.args.len())
            }
            Expr::Lit(l) => match &l.lit {
                syn::Lit::Byte(_) => Some("u8".into()),
                syn::Lit::Bool(_) => Some("bool".into()),
                syn::Lit::Int(n) => {
                    let ty = n.suffix();
                    // Only the identity integer conversion exists for an
                    // unsuffixed u8/i8 destination. Never guess a wider type.
                    if ty.is_empty() {
                        matches!(dest, "u8" | "i8").then(|| dest.to_owned())
                    } else {
                        width(ty).map(|_| ty.to_owned())
                    }
                }
                _ => None,
            },
            Expr::Unary(u)
                if matches!(u.op, syn::UnOp::Neg(_)) && matches!(&*u.expr, Expr::Lit(_)) =>
            {
                self.error_value(f, &u.expr, dest)
            }
            Expr::Tuple(t) if t.elems.is_empty() => Some("()".into()),
            Expr::Path(p) if p.qself.is_none() => {
                if p.path
                    .get_ident()
                    .is_some_and(|k| self.local(&k.to_string()).is_some())
                {
                    if self.program.rules.supports_v6() {
                        let slot = self.slot(e)?;
                        match &self.s.locals[slot].1 {
                            Val::Data(i) if !self.movable(&self.s.locals[slot].1) => {
                                return Some(self.s.data[*i].ty.clone())
                            }
                            Val::Tag(id, _) => return Some(id.clone()),
                            _ => (),
                        }
                    }
                    return payload(self.program, f, self.parameter(f, p)?);
                }
                let id = self.program.resolve(&f.module, &p.path).ok()?;
                if let Some((ty, _)) = self.program.constants.get(&id) {
                    return Some(ty.clone());
                }
                self.program.variant(&id).map(|(ty, _)| ty.to_owned())
            }
            _ => None,
        }
    }

    pub(super) fn propagation(&self, f: &Function, operand: &Expr) -> Option<Conversion> {
        let dest = output(self.program, f)?;
        if dest == "::Option" {
            return Some(Conversion::Identity);
        }
        let modern = self.program.rules.supports_v3();
        let source = match operand {
            Expr::Path(p) => error_ty(self.program, f, self.parameter(f, p)?),
            Expr::Call(c) => {
                let Expr::Path(p) = &*c.func else { return None };
                let id = self.program.resolve(&f.module, &p.path).ok()?;
                output(self.program, self.program.functions.get(&id)?)
            }
            Expr::Paren(p) => return self.propagation(f, &p.expr),
            Expr::MethodCall(m) if modern && m.turbofish.is_none() && m.args.len() == 1 => {
                let arg = &m.args[0];
                if m.method == "ok_or" {
                    self.error_value(f, arg, &dest)
                } else if m.method == "ok_or_else" {
                    if let Expr::Path(p) = arg {
                        let src = self.produced_error(f, p, 0)?;
                        return conversion(&src, &dest);
                    }
                    let Expr::Closure(c) = arg else { return None };
                    if !c.inputs.is_empty() || !matches!(c.output, syn::ReturnType::Default) {
                        return None;
                    }
                    self.error_value(f, &c.body, &dest)
                } else {
                    None
                }
            }
            _ => None,
        }?;
        // Only the v0.6 checked integer injection may widen a pre-built
        // Result. The source payload is validated on the Err branch.
        if source != dest
            && (!modern || (!self.program.rules.supports_v6() && matches!(operand, Expr::Path(_))))
        {
            return None;
        }
        conversion(&source, &dest)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn widening_requires_type_and_range() {
        for (source, target) in [("u8", "i16"), ("i16", "i32"), ("u32", "i64"), ("u8", "u32")] {
            assert!(matches!(
                conversion(source, target),
                Some(Conversion::Widen(..))
            ));
        }
        for (source, target) in [
            ("u16", "i16"),
            ("u64", "usize"),
            ("isize", "i64"),
            ("i8", "u16"),
            ("bool", "u8"),
            ("Fault", "u32"),
        ] {
            assert!(conversion(source, target).is_none());
        }
    }
}
