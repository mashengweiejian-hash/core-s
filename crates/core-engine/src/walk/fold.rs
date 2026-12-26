//! Induction over a non-mutating slice cursor. The grammar lowers the
//! entire closure to one primitive transition. No user callback, capture,
//! resource operation or deferred destructor can occur on a back edge.
use super::{
    iterators::{binding, closure},
    *,
};
use std::cmp::Ordering::Equal;
use syn::{BinOp, ExprMethodCall, Pat};

enum Transition {
    Checked(String),
    Plain(BinOp),
}

fn name(e: &Expr, key: &str) -> bool {
    matches!(e, Expr::Path(p) if p.qself.is_none() && p.path.is_ident(key))
}

fn expression(e: &Expr) -> &Expr {
    match e {
        Expr::Paren(p) => expression(&p.expr),
        Expr::Block(b) if b.label.is_none() => match b.block.stmts.as_slice() {
            [syn::Stmt::Expr(tail, None)] => expression(tail),
            _ => e,
        },
        _ => e,
    }
}

impl Machine<'_> {
    fn transition(&self, f: &Function, e: &Expr) -> Run<Transition> {
        let c = closure(e, 2)?;
        let acc = binding(&c.inputs[0])?;
        let (item, by_value) = match &c.inputs[1] {
            Pat::Reference(p) if p.mutability.is_none() => (binding(&p.pat)?, true),
            p => (binding(p)?, false),
        };
        let element = |arg: &Expr| {
            if by_value {
                name(arg, &item)
            } else {
                matches!(arg,Expr::Unary(u) if matches!(u.op,syn::UnOp::Deref(_)) && name(&u.expr,&item))
            }
        };
        match expression(&c.body) {
            Expr::MethodCall(m)
                if m.turbofish.is_none()
                    && m.args.len() == 1
                    && (m.method == "checked_add" || m.method == "checked_sub")
                    && name(&m.receiver, &acc)
                    && element(&m.args[0]) =>
            {
                Ok(Transition::Checked(m.method.to_string()))
            }
            // Diagnose plain arithmetic under the same invariant. A callback
            // with a different constructor or a local named Some is not this case.
            Expr::Call(call) if call.args.len() == 1 => {
                if let (Expr::Path(p), Expr::Binary(b)) = (&*call.func, &call.args[0]) {
                    if p.qself.is_none()
                        && self.program.resolve(&f.module, &p.path).as_deref()
                            == Ok("::Option::Some")
                        && !p.path.get_ident().is_some_and(|i| {
                            self.local(&i.to_string()).is_some() || i == &acc || i == &item
                        })
                        && matches!(b.op, BinOp::Add(_) | BinOp::Sub(_))
                        && name(&b.left, &acc)
                        && (element(&b.right) || name(&b.right, &item))
                    {
                        return Ok(Transition::Plain(b.op));
                    }
                }
                unknown(e.span(), "FOLD_TRANSITION")
            }
            _ => unknown(e.span(), "FOLD_TRANSITION"),
        }
    }

    fn fold_step(&mut self, ty: &str, acc: Num, op: &Transition, at: Span) -> Run {
        let item = Num::named(ty, &self.s.domain.fresh("item")).unwrap();
        let next = match op {
            Transition::Checked(method) => self.safe_op(acc, item, method, at)?,
            Transition::Plain(op) => Val::sum("Some", self.integer(&acc, &item, op, at)?),
        };
        match &next {
            Val::Sum("None", _) => self.s.trace.push("try_fold: first overflow -> None".into()),
            Val::Sum("Some", v) if matches!(&**v, Val::Int(k) if in_range(k, ty)) => {}
            _ => return unknown(at, "FOLD_INVARIANT"),
        }
        Ok(next)
    }

    pub(super) fn try_fold(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        let at = m.span();
        let Expr::MethodCall(it) = &*m.receiver else {
            return unknown(at, "ITERATOR_CHAIN");
        };
        let (key, ty) = self.slice_source(f, it, "iter", 0)?;
        if m.args.len() != 2 || !matches!(&m.args[0], Expr::Lit(_) | Expr::Path(_) | Expr::Unary(_))
        {
            return unknown(at, "FOLD_INITIAL");
        }
        let op = self.transition(f, &m.args[1])?;
        let Val::Int(seed) = self.eval(f, &m.args[0])? else {
            return unknown(at, "FOLD_INITIAL");
        };
        // Rust type-checks the homogeneous operation. Untyped literals in
        // Some(a + n) inherit the item type. No cross-width casts.
        let seed = if seed.range_width().is_none() {
            seed.typed(&ty)
        } else {
            seed
        };
        if !in_range(&seed, &ty) {
            return unknown(at, "FOLD_INITIAL");
        }
        let len = Num::len(&key);
        if self.compare(&len, &Num::constant(0), at)? == Equal {
            return Ok(Val::sum("Some", Val::Int(seed)));
        }
        self.s.trace.push("try_fold: first item".into());
        let next = self.fold_step(&ty, seed, &op, m.args[1].span())?;
        if matches!(next, Val::Sum("None", _))
            || self.compare(&len, &Num::constant(1), at)? == Equal
        {
            return Ok(next);
        }
        // I(j): j successful transitions, 1 <= j < len, accumulator in T.
        // Success restores I or returns Some at the last item. Failure exits
        // immediately. A fresh T covers every prefix, not just the first one.
        self.s
            .trace
            .push(format!("try_fold: 1 <= j < len, acc in {ty}"));
        let any = Num::named(&ty, &self.s.domain.fresh("accumulator")).unwrap();
        self.fold_step(&ty, any, &op, m.args[1].span())
    }
}

fn in_range(n: &Num, ty: &str) -> bool {
    let bounds = Num::named(ty, "").and_then(|t| t.range_width());
    n.range_width() == bounds
        && bounds.is_some_and(|(lo, hi)| lo <= n.low && n.low <= n.high && n.high <= hi)
}

// The empty result belongs to the closure's actual residual family. Resolve
// constructors before iteration, without evaluating the body on an empty input.
impl Machine<'_> {
    fn fold_family(&self, f: &Function, e: &Expr, acc: &str) -> Option<&'static str> {
        match e {
            Expr::Paren(p) => self.fold_family(f, &p.expr, acc),
            Expr::Block(b) => match b.block.stmts.last()? {
                syn::Stmt::Expr(x, None) => self.fold_family(f, x, acc),
                _ => None,
            },
            Expr::If(i) => self.fold_family(f, &i.else_branch.as_ref()?.1, acc),
            Expr::Call(c) if c.args.len() == 1 => {
                let Expr::Path(p) = &*c.func else { return None };
                if p.qself.is_some() || self.slot(&c.func).is_some() {
                    return None;
                }
                match self.program.resolve(&f.module, &p.path).ok()?.as_str() {
                    "::Result::Ok" | "::Result::Err" => Some("Ok"),
                    "::Option::Some" => Some("Some"),
                    _ => None,
                }
            }
            Expr::MethodCall(m)
                if matches!(m.method.to_string().as_str(), "checked_add" | "checked_sub")
                    && m.args.len() == 1
                    && name(&m.receiver, acc)
                    && m.turbofish.is_none() =>
            {
                Some("Some")
            }
            _ => None,
        }
    }
    pub(super) fn fold_seed(
        &mut self,
        f: &Function,
        m: &ExprMethodCall,
        item_ty: Option<&str>,
    ) -> Run<(&'static str, Num)> {
        let Expr::Closure(c) = &m.args[1] else {
            return unknown(m.span(), "ITERATOR_CLOSURE");
        };
        let Some(family) = self.fold_family(
            f,
            &c.body,
            &c.inputs
                .first()
                .and_then(|p| binding(p).ok())
                .unwrap_or_default(),
        ) else {
            return unknown(c.span(), "FOLD_TRANSITION");
        };
        let Val::Int(n) = self.eval(f, &m.args[0])? else {
            return unknown(m.span(), "FOLD_INITIAL");
        };
        // Infer the type of a bare seed only for the existing homogeneous
        // primitive transition. A mapped item can have a different width.
        let n = match item_ty {
            Some(t) if n.range_width().is_none() && self.transition(f, &m.args[1]).is_ok() => {
                n.typed(t)
            }
            _ => n,
        };
        let Some((lo, hi)) = n.range_width() else {
            return unknown(m.span(), "FOLD_INITIAL");
        };
        if n.low < lo || n.high > hi {
            return unknown(m.span(), "FOLD_INITIAL");
        }
        Ok((family, n))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn induction_preserves_pending_owner_on_all_three_partitions() {
        let program = Index {
            rules: Rules::V03,
            ..Default::default()
        };
        let ticket = Object {
            ty: "test::Token".into(),
            state: "live".into(),
            disposed: false,
            finished: false,
        };
        for method in ["checked_add", "checked_sub"] {
            let mut tags = Vec::new();
            for choice in 0..3 {
                let mut m = Machine {
                    program: &program,
                    s: Frame {
                        choices: vec![choice],
                        objects: vec![ticket.clone()],
                        ..Default::default()
                    },
                };
                let step = Transition::Checked(method.into());
                let acc = Num::named("i64", "prefix").unwrap();
                let Ok(value) = m.fold_step("i64", acc, &step, Span::call_site()) else {
                    panic!("missing arithmetic branch");
                };
                assert_eq!(m.s.used, 1);
                assert!(m.s.objects == [ticket.clone()]);
                tags.push(value.label().to_owned());
            }
            assert_eq!(tags, ["Some", "None", "None"]);
        }
    }
}
