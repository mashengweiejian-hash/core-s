//! Concrete calls are interpreted against the original body. No callee
//! summary is reused between type arguments, including successful ones.
use super::*;
use crate::proof::Instance;
use syn::{ExprPath, FnArg, GenericParam, Pat, ReturnType, Stmt, TypeParamBound};

fn direct(e: &Expr, name: &str) -> bool {
    matches!(e, Expr::Path(p) if p.qself.is_none() && p.path.is_ident(name))
}
fn parameter(arg: &FnArg) -> Option<(&syn::Ident, &Type)> {
    let FnArg::Typed(t) = arg else { return None };
    let Pat::Ident(p) = &*t.pat else { return None };
    (p.by_ref.is_none()
        && p.mutability.is_none()
        && p.subpat.is_none()
        && t.attrs.is_empty()
        && p.attrs.is_empty())
    .then_some((&p.ident, &t.ty))
}
fn scalar(ty: &Type) -> bool {
    matches!(ty,Type::Path(t) if t.qself.is_none() && t.path.get_ident().is_some_and(|k|core_spec::scalar(&k.to_string())))
}
fn primitive(value: &Val) -> bool {
    matches!(value, Val::Bool(_) | Val::Int(_))
}

impl Machine<'_> {
    pub(super) fn direct_target(
        &self,
        f: &Function,
        c: &syn::ExprCall,
        p: &ExprPath,
    ) -> Run<String> {
        if self.program.rules == Rules::V10
            && p.qself.is_none()
            && p.path.leading_colon.is_none()
            && p.path.segments.len() == 2
            && p.path.segments[0].ident == "Self"
            && p.path.segments.iter().all(|s| s.arguments.is_none())
        {
            if let Some(owner) = self
                .s
                .stack
                .last()
                .and_then(|id| self.program.local.methods.get(id))
            {
                let key = format!("{owner}::{}", p.path.segments[1].ident);
                if self.program.local.methods.get(&key) == Some(owner) {
                    return Ok(key);
                }
            }
            return unknown(p.span(), "METHOD_BINDING");
        }
        let normal = self.program.call_target(&f.module, &p.path);
        if !self.program.rules.supports_v6() {
            return normal.map_err(|why| Signal::Stop("UNKNOWN", why, c.span()));
        }
        if let Ok(target) = normal {
            return Ok(target);
        }
        let err = |why| Signal::Stop("UNKNOWN", why, p.span());
        let mut base = p.path.clone();
        let Some(seg) = base.segments.last_mut() else {
            return Err(err("EMPTY_PATH"));
        };
        if !matches!(&seg.arguments, syn::PathArguments::AngleBracketed(_)) {
            return normal.map_err(err);
        }
        seg.arguments = syn::PathArguments::None;
        let id = self.program.resolve(&f.module, &base).map_err(err)?;
        if base
            .get_ident()
            .is_some_and(|i| self.local(&i.to_string()).is_some())
            || self
                .program
                .functions
                .get(&id)
                .is_none_or(|g| g.body.sig.generics.params.is_empty())
        {
            return Err(err("GENERIC_ARGUMENT"));
        }
        Ok(id)
    }

    pub(super) fn qualified(&self, f: &Function, p: &ExprPath, args: &[Val]) -> Run<String> {
        let at = p.span();
        let q = p.qself.as_ref().unwrap();
        if q.as_token.is_none() || q.position == 0 || q.position + 1 != p.path.segments.len() {
            return unknown(at, "TRAIT_BINDING");
        }
        let Type::Path(t) = &*q.ty else {
            return unknown(at, "TRAIT_BINDING");
        };
        let mut path = p.path.clone();
        let name = path.segments.pop().unwrap().into_value();
        path.segments.pop_punct();
        if t.qself.is_some() || !name.arguments.is_none() {
            return unknown(at, "TRAIT_BINDING");
        }
        let bind = |p: &syn::Path| {
            self.program
                .resolve(&f.module, p)
                .map_err(|why| Signal::Stop("UNKNOWN", why, at))
        };
        let ty = bind(&t.path)?;
        let tr = bind(&path)?;
        if ty.split("::").next() != f.module.split("::").next() {
            return unknown(at, "TRAIT_BINDING");
        }
        let id = self
            .program
            .qualified_target(&ty, &tr, &name.ident.to_string())
            .map_err(|why| Signal::Stop("UNKNOWN", why, at))?;
        let method = &self.program.functions[&id];
        let n = usize::from(method.body.sig.receiver().is_some());
        if (n == 1 && args.first().and_then(|v| self.receiver_type(v)) != Some(ty.as_str()))
            || !args.iter().skip(n).all(primitive)
        {
            return unknown(at, "TRAIT_ARGUMENT");
        }
        Ok(id)
    }

    pub(super) fn dispatch_method(
        &self,
        f: &Function,
        m: &syn::ExprMethodCall,
        ty: &str,
    ) -> Run<String> {
        if ty.split("::").next() != f.module.split("::").next() {
            return unknown(m.span(), "METHOD_BINDING");
        }
        let name = m.method.to_string();
        let binding = self.s.stack.last().and_then(|id| self.s.instances.get(id));
        let result = match binding {
            Some(inst) if inst.ty == ty && !inst.bound.is_empty() => {
                self.program.qualified_target(ty, &inst.bound, &name)
            }
            _ => self.program.method_target(&f.module, ty, &name),
        };
        result.map_err(|why| Signal::Stop("UNKNOWN", why, m.span()))
    }

    // The bound helper has one borrowed type parameter and scalar side
    // arguments. Only direct forwarding is admitted: no coercion sites,
    // hidden local bindings, type-level operations or nested closures.
    fn binding(
        &self,
        g: &Function,
        args: &[Val],
        at: Span,
        actual: Option<&str>,
    ) -> Run<(String, String)> {
        let sig = &g.body.sig;
        let unsupported = Signal::Stop("UNKNOWN", "GENERIC_BINDING", at);
        let mut generics = sig.generics.params.iter();
        let Some(GenericParam::Type(t)) = generics.next() else {
            return Err(unsupported);
        };
        if generics.next().is_some()
            || sig.generics.where_clause.is_some()
            || !t.attrs.is_empty()
            || t.default.is_some()
            || args.len() != sig.inputs.len()
            || g.contract.is_some()
        {
            return Err(unsupported);
        }
        let Some((first, ty)) = sig.inputs.first().and_then(parameter) else {
            return Err(unsupported);
        };
        let typed = |ty: &Type| matches!(ty,Type::Path(p) if p.qself.is_none() && p.path.is_ident(&t.ident));
        let [Stmt::Expr(e, semi)] = &g.body.block.stmts[..] else {
            return Err(unsupported);
        };
        let name = first.to_string();
        if t.bounds.is_empty()
            && typed(ty)
            && args.len() == 1
            && semi.is_none()
            && matches!(&sig.output,ReturnType::Type(_,out) if typed(out))
            && direct(e, &name)
        {
            let ty = match &args[0] {
                Val::Bool(_) => "bool",
                Val::Int(_) => actual.ok_or(unsupported)?,
                _ => return Err(unsupported),
            };
            return Ok((ty.into(), String::new()));
        }
        let Type::Reference(r) = ty else {
            return Err(unsupported);
        };
        if r.lifetime.is_some()
            || !typed(&r.elem)
            || t.bounds.len() != 1
            || !sig
                .inputs
                .iter()
                .skip(1)
                .all(|p| parameter(p).is_some_and(|(_, t)| scalar(t)))
            || !args.iter().skip(1).all(primitive)
            || matches!(&sig.output,ReturnType::Type(_,t) if !scalar(t) && !matches!(&**t,Type::Tuple(t) if t.elems.is_empty()))
        {
            return Err(unsupported);
        }
        let Some(TypeParamBound::Trait(b)) = t.bounds.first() else {
            return Err(unsupported);
        };
        if b.lifetimes.is_some() || !matches!(b.modifier, syn::TraitBoundModifier::None) {
            return Err(unsupported);
        }
        let Some(ty) = self.receiver_type(&args[0]) else {
            return Err(unsupported);
        };
        if !(self.program.local.plain.contains(ty) || self.managed(ty).is_some())
            || r.mutability.is_some() && !matches!(args[0], Val::Record(_) | Val::Loan(_))
        {
            return Err(unsupported);
        }
        let Ok(bound) = self.program.resolve(&g.module, &b.path) else {
            return Err(unsupported);
        };
        if !self.program.has_impl(ty, &bound) {
            return Err(unsupported);
        }
        let side = |e: &Expr| {
            matches!(e, Expr::Lit(_))
                || sig
                    .inputs
                    .iter()
                    .skip(1)
                    .any(|a| parameter(a).is_some_and(|(i, _)| direct(e, &i.to_string())))
        };
        match e {
            Expr::MethodCall(m) if direct(&m.receiver, &name) && m.args.iter().all(side) => (),
            Expr::Call(c)
                if c.args.first().is_some_and(|r| direct(r, &name))
                    && c.args.iter().skip(1).all(side) =>
            {
                let Expr::Path(p) = &*c.func else {
                    return Err(unsupported);
                };
                if p.qself.is_some()
                    || !self
                        .program
                        .resolve(&g.module, &p.path)
                        .ok()
                        .and_then(|k| self.program.functions.get(&k))
                        .is_some_and(|next| !next.body.sig.generics.params.is_empty())
                {
                    return Err(unsupported);
                }
            }
            _ => return Err(unsupported),
        }
        Ok((ty.to_owned(), bound))
    }

    pub(super) fn specialize(
        &mut self,
        target: &str,
        g: &Function,
        args: Vec<Val>,
        call: &syn::ExprCall,
        caller: &Function,
    ) -> Run {
        let at = call.span();
        let actual = call.args.first().and_then(|expr| match expr {
            Expr::Path(p) if p.qself.is_none() => {
                let name = p.path.get_ident()?.to_string();
                let slot = self.local(&name)?.checked_sub(self.s.owner_floor)?;
                let (id, ty) = parameter(caller.body.sig.inputs.iter().nth(slot)?)?;
                let Type::Path(path) = ty else { return None };
                (id == &name && scalar(ty)).then(|| path.path.get_ident().unwrap().to_string())
            }
            Expr::Lit(l) => {
                if let syn::Lit::Int(n) = &l.lit {
                    Num::named(n.suffix(), "").map(|_| n.suffix().to_owned())
                } else {
                    None
                }
            }
            _ => None,
        });
        let (ty, bound) = self.binding(g, &args, at, actual.as_deref())?;
        if let Expr::Path(p) = &*call.func {
            if let syn::PathArguments::AngleBracketed(t) =
                &p.path.segments.last().unwrap().arguments
            {
                let Some(syn::GenericArgument::Type(Type::Path(arg))) = t.args.first() else {
                    return unknown(at, "GENERIC_ARGUMENT");
                };
                let matches = if bound.is_empty() {
                    arg.path.is_ident(ty.as_str())
                } else {
                    self.program
                        .resolve(&caller.module, &arg.path)
                        .ok()
                        .as_ref()
                        == Some(&ty)
                };
                if t.args.len() != 1 || arg.qself.is_some() || !matches {
                    return unknown(at, "GENERIC_ARGUMENT");
                }
            }
        }
        let key = format!("{target}::<{ty}>");
        if self.s.stack.contains(&key) {
            return unknown(at, "GENERIC_RECURSION");
        }
        if self
            .s
            .stack
            .iter()
            .filter(|k| self.s.instances.contains_key(*k))
            .count()
            >= 8
        {
            return unknown(at, "GENERIC_DEPTH_LIMIT");
        }
        if !self.s.instances.contains_key(&key) && self.s.instances.len() >= 32 {
            return unknown(at, "GENERIC_INSTANCE_LIMIT");
        }
        self.s.instances.insert(
            key.clone(),
            Instance {
                rules: self.program.rules.name().into(),
                definition: target.into(),
                ty,
                bound,
            },
        );
        self.invoke(&key, g, Some(args))
    }
}
