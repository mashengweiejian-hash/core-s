//! Strict scalar combinators. Validate captures even when the closure body is skipped.
use super::*;
use syn::{
    visit::{self, Visit},
    ExprMethodCall, Pat,
};
// Shared by iterator and sum callbacks. Never evaluate an assignment to
// a captured Copy value against the enclosing slot of a move closure.
pub(super) fn compound_assignment(op: &syn::BinOp) -> bool {
    use syn::BinOp;
    matches!(
        op,
        BinOp::AddAssign(_)
            | BinOp::SubAssign(_)
            | BinOp::MulAssign(_)
            | BinOp::DivAssign(_)
            | BinOp::RemAssign(_)
            | BinOp::BitAndAssign(_)
            | BinOp::BitOrAssign(_)
            | BinOp::BitXorAssign(_)
            | BinOp::ShlAssign(_)
            | BinOp::ShrAssign(_)
    )
}

#[derive(Default)]
struct Uses {
    names: BTreeSet<String>,
    unsupported: bool,
    modern: bool,
}
impl<'a> Visit<'a> for Uses {
    fn visit_expr_path(&mut self, x: &'a syn::ExprPath) {
        if let Some(i) = x.path.get_ident() {
            self.names.insert(i.to_string());
        }
    }
    fn visit_stmt_macro(&mut self, stmt: &'a syn::StmtMacro) {
        // A macro statement has no Expr::Macro parent. Its token tree may
        // contain writes and captures invisible to the expression visitor.
        if self.modern && (!stmt.mac.path.is_ident("panic") || !stmt.mac.tokens.is_empty()) {
            self.unsupported = true;
        }
        visit::visit_stmt_macro(self, stmt);
    }
    fn visit_expr(&mut self, e: &'a Expr) {
        if matches!(
            e,
            Expr::Assign(_)
                | Expr::Reference(_)
                | Expr::Closure(_)
                | Expr::Async(_)
                | Expr::Break(_)
                | Expr::Continue(_)
        ) || matches!(e, Expr::Binary(b)
            if matches!(b.op, syn::BinOp::AddAssign(_) | syn::BinOp::SubAssign(_))
                || (self.modern && compound_assignment(&b.op)))
            || matches!(e,Expr::Macro(m) if !m.mac.path.is_ident("panic") || !m.mac.tokens.is_empty())
        {
            self.unsupported = true;
        }
        visit::visit_expr(self, e);
    }
}
impl Machine<'_> {
    pub(super) fn combine(&mut self, f: &Function, m: &ExprMethodCall, receiver: Val) -> Run {
        let at = m.span();
        let Val::Sum(tag, inner) = receiver else {
            return unknown(at, "SUM_RECEIVER");
        };
        if self.program.rules == Rules::V06 && self.movable(&inner) {
            return unknown(at, "OWNED_SUM");
        }
        let arg = &m.args[0];
        let op = m.method.to_string();
        let apply = match (op.as_str(), tag) {
            ("ok_or", "Some" | "None") => {
                let alt = self.eval(f, arg)?;
                let copy_error = self.program.rules == Rules::V06
                    && (matches!(&alt,Val::Data(_) if !self.movable(&alt))
                        || matches!(&alt, Val::Tag(..)));
                if !copy_error && !matches!(alt, Val::Bool(_) | Val::Int(_) | Val::Unit) {
                    return unknown(at, "SUM_PAYLOAD");
                }
                if copy_error && tag == "Some" {
                    self.dispose(alt, at)?;
                    return Ok(Val::sum("Ok", *inner));
                }
                return Ok(if tag == "Some" {
                    Val::sum("Ok", *inner)
                } else {
                    Val::sum("Err", alt)
                });
            }
            ("ok_or_else", "Some" | "None") => tag == "None",
            ("map_err", "Ok" | "Err") => tag == "Err",
            ("map" | "and_then", _) => matches!(tag, "Ok" | "Some"),
            _ => return unknown(at, "SUM_COMBINATOR"),
        };
        let value = (op != "ok_or_else").then(|| (*inner).clone());
        let result = match arg {
            Expr::Closure(cl) => {
                if cl.asyncness.is_some()
                    || cl.movability.is_some()
                    || cl.lifetimes.is_some()
                    || cl.inputs.len() != usize::from(value.is_some())
                {
                    return unknown(at, "CLOSURE_SIGNATURE");
                }
                let mut uses = Uses {
                    modern: self.program.rules == Rules::V06,
                    ..Uses::default()
                };
                uses.visit_expr(&cl.body);
                let mut local = None;
                let mut nested = Function {
                    module: f.module.clone(),
                    file: f.file.clone(),
                    body: f.body.clone(),
                    contract: None,
                };
                nested.body.sig.inputs.clear();
                nested.body.sig.output = cl.output.clone();
                if let Some(p) = cl.inputs.first() {
                    let pat = if let Pat::Type(t) = p {
                        nested.body.sig.inputs.push(syn::FnArg::Typed(t.clone()));
                        &*t.pat
                    } else {
                        p
                    };
                    match pat {
                        Pat::Ident(i) if i.by_ref.is_none() && i.subpat.is_none() => {
                            local = Some(i.ident.to_string());
                            uses.names.remove(&i.ident.to_string());
                        }
                        Pat::Wild(_) => (),
                        _ => return unknown(p.span(), "CLOSURE_PATTERN"),
                    }
                }
                if uses.unsupported
                    || uses.names.iter().filter_map(|n| self.local(n)).any(|i| {
                        !matches!(self.s.locals[i].1, Val::Int(_) | Val::Bool(_) | Val::Unit)
                    })
                {
                    return unknown(at, "CLOSURE_CAPTURE");
                }
                if !apply {
                    None
                } else {
                    let base = self.s.locals.len();
                    let insert = self.s.insertion.take();
                    if let Some(k) = local {
                        self.s.locals.push((k, value.unwrap()))
                    }
                    let out = match self.eval(&nested, &cl.body) {
                        Ok(v) | Err(Signal::Return(v)) => v,
                        Err(e) => return Err(e),
                    };
                    self.cleanup(base, at)?;
                    self.s.insertion = insert;
                    Some(out)
                }
            }
            Expr::Path(p)
                if p.qself.is_none()
                    && !p
                        .path
                        .get_ident()
                        .is_some_and(|i| self.local(&i.to_string()).is_some()) =>
            {
                let target = self
                    .program
                    .resolve(&f.module, &p.path)
                    .map_err(|_| Signal::Stop("UNKNOWN", "CALLBACK", at))?;
                let Some(g) = self.program.functions.get(&target) else {
                    return unknown(at, "CALLBACK");
                };
                if g.module != f.module
                    && !g.contract.as_ref().is_some_and(|c| {
                        (!self.s.no_alloc || c.no_alloc) && (!self.s.no_panic || c.no_panic)
                    })
                {
                    return unknown(at, "MISSING_CONTRACT");
                }
                if apply {
                    Some(self.invoke(&target, g, Some(value.into_iter().collect()))?)
                } else {
                    None
                }
            }
            _ => return unknown(at, "CALLBACK"),
        };
        let Some(v) = result else {
            return Ok(if op == "ok_or_else" {
                Val::sum("Ok", *inner)
            } else if tag == "None" && matches!(*inner, Val::Env(_)) {
                // map / and_then may change the payload type. A skipped
                // callback cannot establish Default dispatch on that type.
                Val::sum("None", Val::Unit)
            } else {
                Val::Sum(tag, inner)
            });
        };
        if matches!(v, Val::Own(_) | Val::Ref(_) | Val::Record(_)) {
            return unknown(at, "RESOURCE_CONTAINER");
        }
        match op.as_str() {
            "and_then" if matches!(v, Val::Sum(..)) => Ok(v),
            "map" | "map_err" => Ok(Val::sum(tag, v)),
            "ok_or_else" => Ok(Val::sum("Err", v)),
            _ => unknown(at, "SUM_RESULT"),
        }
    }
}
