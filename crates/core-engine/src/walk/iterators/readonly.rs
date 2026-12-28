//! Two consumers of a closed primitive slice. A total, capture-free
//! predicate has the same existential result in either order. Neither the
//! item nor the reverse cursor can escape, and no suffix effects are skipped.
use super::*;
use syn::{BinOp, Stmt, UnOp};

fn total(expr: &Expr, item: &str) -> bool {
    match expr {
        Expr::Paren(p) => total(&p.expr, item),
        Expr::Lit(l) => matches!(
            l.lit,
            syn::Lit::Bool(_) | syn::Lit::Byte(_) | syn::Lit::Int(_)
        ),
        Expr::Unary(u) if matches!(u.op, UnOp::Deref(_)) => {
            matches!(&*u.expr,Expr::Path(p) if p.qself.is_none() && p.path.is_ident(item))
        }
        Expr::Unary(u) if matches!(u.op, UnOp::Not(_)) => total(&u.expr, item),
        Expr::Binary(b)
            if matches!(
                b.op,
                BinOp::Eq(_)
                    | BinOp::Ne(_)
                    | BinOp::Lt(_)
                    | BinOp::Le(_)
                    | BinOp::Gt(_)
                    | BinOp::Ge(_)
                    | BinOp::And(_)
                    | BinOp::Or(_)
            ) =>
        {
            total(&b.left, item) && total(&b.right, item)
        }
        _ => false,
    }
}

impl Machine<'_> {
    fn slice_exists(&mut self, f: &Function, id: usize, predicate: &Expr, at: Span) -> Run {
        let cursor = &self.s.cursors[id];
        if cursor.dropped
            || !cursor.adapters.is_empty()
            || !matches!(cursor.source, Source::Slice(..))
            || cursor.position != size(0)
        {
            return unknown(at, "READONLY_CURSOR");
        }
        let expr = closure(predicate, 1)?;
        let item = binding(&expr.inputs[0])?;
        if !total(&expr.body, &item) {
            return unknown(at, "READONLY_PREDICATE");
        }
        let cb = self.callback(predicate, 1)?;
        let result = self.consume(f, id, "any", &cb, None, at)?;
        self.drop_callback(cb, at)?;
        Ok(result)
    }

    pub(super) fn reverse_any(
        &mut self,
        f: &Function,
        rev: &ExprMethodCall,
        predicate: &Expr,
        at: Span,
    ) -> Run {
        if rev.turbofish.is_some() || !rev.args.is_empty() {
            return unknown(at, "READONLY_REVERSE");
        }
        let Expr::MethodCall(iter) = &*rev.receiver else {
            return unknown(at, "READONLY_REVERSE");
        };
        let (key, ty) = self.slice_source(f, iter, "iter", 0)?;
        let end = Num::len(&key);
        let Val::Cursor(id) = self.cursor(Source::Slice(key, ty), end) else {
            unreachable!()
        };
        let answer = self.slice_exists(f, id, predicate, at)?;
        self.drop_cursor(id, at)?;
        Ok(answer)
    }

    pub(in crate::walk) fn while_some(&mut self, f: &Function, l: &syn::ExprWhile) -> Run {
        let at = l.span();
        let Expr::Let(test) = &*l.cond else {
            return unknown(at, "READONLY_PATTERN");
        };
        let (Pat::TupleStruct(some), Expr::MethodCall(next)) = (&*test.pat, &*test.expr) else {
            return unknown(at, "READONLY_PATTERN");
        };
        if some.qself.is_some()
            || !some.path.is_ident("Some")
            || some.elems.len() != 1
            || self.program.resolve(&f.module, &some.path).as_deref() != Ok("::Option::Some")
            || next.method != "next"
            || !next.args.is_empty()
            || next.turbofish.is_some()
            || !matches!(&*next.receiver, Expr::Path(_))
        {
            return unknown(at, "READONLY_CURSOR");
        }
        let Some(slot) = self.slot(&next.receiver) else {
            return unknown(at, "READONLY_CURSOR");
        };
        let Val::Cursor(id) = self.s.locals[slot].1 else {
            return unknown(at, "READONLY_CURSOR");
        };
        let [Stmt::Expr(Expr::If(branch), _)] = l.body.stmts.as_slice() else {
            return unknown(at, "READONLY_BODY");
        };
        let [Stmt::Expr(Expr::Return(ret), _)] = branch.then_branch.stmts.as_slice() else {
            return unknown(at, "READONLY_EXIT");
        };
        let Some(Expr::Lit(lit)) = ret.expr.as_deref() else {
            return unknown(at, "READONLY_EXIT");
        };
        let syn::Lit::Bool(result) = &lit.lit else {
            return unknown(at, "READONLY_EXIT");
        };
        if branch.else_branch.is_some() || !branch.attrs.is_empty() || !ret.attrs.is_empty() {
            return unknown(at, "READONLY_BODY");
        }
        let pat = &some.elems[0];
        binding(pat)?;
        let cond = &branch.cond;
        let predicate = syn::parse_quote!(|#pat| #cond);
        match self.slice_exists(f, id, &predicate, at)? {
            Val::Bool(true) => Err(Signal::Return(Val::Bool(result.value))),
            Val::Bool(false) => Ok(Val::Unit),
            _ => unknown(at, "READONLY_PREDICATE"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fixed_predicates_exclude_effects_and_external_state() {
        assert!(total(&syn::parse_quote!(*k > 0 && *k != 9), "k"));
        for expr in [
            "*other==0",
            "*k+1==0",
            "{n+=1;true}",
            "test(k)",
            "it.next().is_some()",
            "panic!()",
        ] {
            assert!(!total(&syn::parse_str(expr).unwrap(), "k"));
        }
    }
}
