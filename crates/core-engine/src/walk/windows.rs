//! A window is a fresh read-only view of exactly K primitive elements.
//! The predicate never changes the surrounding state, including on false.
use super::{
    iterators::{binding, closure},
    *,
};
use std::cmp::Ordering::{Equal, Less};
use syn::{BinOp, ExprMethodCall, Lit, Pat, Stmt};

fn literal_panic(m: &syn::Macro) -> bool {
    m.path.is_ident("panic") && (m.tokens.is_empty() || m.parse_body::<syn::LitStr>().is_ok())
}

impl Machine<'_> {
    pub(super) fn window_source(
        &mut self,
        f: &Function,
        m: &ExprMethodCall,
    ) -> Run<(String, String, i128)> {
        let (key, ty) = self.slice_source(f, m, "windows", 1)?;
        Ok((key, ty, self.window_width(f, &m.args[0])?))
    }

    pub(super) fn window_width(&mut self, f: &Function, arg: &Expr) -> Run<i128> {
        let width = match arg {
            Expr::Lit(l) => match &l.lit {
                Lit::Int(i) => i.base10_parse::<usize>().ok().map(|k| k as i128),
                _ => None,
            },
            Expr::Path(p)
                if p.qself.is_none()
                    && !p
                        .path
                        .get_ident()
                        .is_some_and(|i| self.local(&i.to_string()).is_some()) =>
            {
                self.program
                    .resolve(&f.module, &p.path)
                    .ok()
                    .and_then(|id| self.program.constants.get(&id))
                    .filter(|(t, _)| t == "usize")
                    .map(|(_, k)| *k)
            }
            _ => None,
        };
        match width {
            Some(0) => self.panic_risk(arg.span(), "ZERO_WINDOW"),
            Some(k) if k > 0 => Ok(k),
            _ => unknown(arg.span(), "WINDOW_WIDTH"),
        }
    }

    // Only the window and primitive scalar captures are visible. Validate
    // syntax even when the input length prevents invoking the predicate.
    fn predicate(&self, f: &Function, param: &str, e: &Expr) -> bool {
        let valid = |sub: &Expr| self.predicate(f, param, sub);
        let window =
            |sub: &Expr| matches!(sub,Expr::Path(p) if p.qself.is_none() && p.path.is_ident(param));
        let block = |b: &syn::Block| {
            b.stmts.iter().all(|s| match s {
                Stmt::Expr(x, _) => valid(x),
                Stmt::Local(l)
                    if matches!(l.pat, Pat::Wild(_))
                        || (binding(&l.pat).is_ok()
                            && l.init
                                .as_ref()
                                .is_some_and(|i| matches!(&*i.expr, Expr::Call(_)))) =>
                {
                    l.init
                        .as_ref()
                        .is_some_and(|i| i.diverge.is_none() && valid(&i.expr))
                }
                Stmt::Macro(m) => literal_panic(&m.mac),
                _ => false,
            })
        };
        match e {
            Expr::Paren(x) => valid(&x.expr),
            Expr::Lit(l) => matches!(
                l.lit,
                Lit::Bool(_) | Lit::Byte(_) | Lit::Int(_) | Lit::ByteStr(_)
            ),
            Expr::Path(p) if p.qself.is_none() => {
                if window(e) {
                    return true;
                }
                if let Some(i) = p.path.get_ident().and_then(|n| self.local(&n.to_string())) {
                    return matches!(self.s.locals[i].1, Val::Int(_) | Val::Bool(_));
                }
                self.program
                    .resolve(&f.module, &p.path)
                    .is_ok_and(|id| self.program.constants.contains_key(&id))
            }
            Expr::Index(x) => window(&x.expr) && valid(&x.index),
            Expr::Unary(x) => {
                matches!(x.op, syn::UnOp::Not(_) | syn::UnOp::Neg(_)) && valid(&x.expr)
            }
            Expr::Binary(x) => {
                matches!(
                    x.op,
                    BinOp::And(_)
                        | BinOp::Or(_)
                        | BinOp::Eq(_)
                        | BinOp::Ne(_)
                        | BinOp::Lt(_)
                        | BinOp::Le(_)
                        | BinOp::Ge(_)
                        | BinOp::Gt(_)
                        | BinOp::Add(_)
                        | BinOp::Sub(_)
                ) && valid(&x.left)
                    && valid(&x.right)
            }
            Expr::MethodCall(m) => {
                window(&m.receiver)
                    && m.turbofish.is_none()
                    && (m.method == "len" || m.method == "is_empty")
                    && m.args.is_empty()
            }
            Expr::Block(b) => b.label.is_none() && block(&b.block),
            Expr::If(i) => {
                valid(&i.cond)
                    && block(&i.then_branch)
                    && i.else_branch.as_ref().is_none_or(|(_, x)| valid(x))
            }
            Expr::Call(c) if c.args.len() == 1 => {
                let Expr::Path(p) = &*c.func else {
                    return false;
                };
                p.qself.is_none()
                    && self.program.call_target(&f.module, &p.path).as_deref()
                        == Ok(crate::resolve::ALLOC)
                    && valid(&c.args[0])
            }
            Expr::Macro(m) => literal_panic(&m.mac),
            _ => false,
        }
    }

    pub(super) fn window_panic(&self, m: &syn::Macro) -> bool {
        self.program.rules.supports_v3()
            && self
                .s
                .locals
                .last()
                .is_some_and(|(_, v)| matches!(v, Val::Slice(_, Kind::Window(_))))
            && literal_panic(m)
    }

    pub(super) fn window_any(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        let at = m.span();
        let Expr::MethodCall(source) = &*m.receiver else {
            return unknown(at, "ITERATOR_CHAIN");
        };
        let (key, ty, k) = self.window_source(f, source)?;
        if m.args.len() != 1 {
            return unknown(at, "ITERATOR_CLOSURE");
        }
        let c = closure(&m.args[0], 1)?;
        let param = match &c.inputs[0] {
            Pat::Wild(_) => String::new(),
            p => binding(p)?,
        };
        if !self.predicate(f, &param, &c.body) {
            return unknown(c.span(), "WINDOW_PREDICATE");
        }
        if self.compare(&Num::len(&key), &Num::constant(k), at)? == Less {
            return Ok(Val::Bool(false));
        }
        // Every invocation sees some window from the same arbitrary domain.
        // True witnesses the first hit. If every test fails the representative
        // also returns false. No overlap or input-content facts are assumed.
        let window = self.s.domain.fresh("window");
        self.s
            .domain
            .intern(&format!("{window}.len"), k, k)
            .map_err(|why| Signal::Stop("UNKNOWN", why, at))?;
        self.s.trace.push(format!("windows({k}): any"));
        self.s
            .locals
            .push((param, Val::Slice(window, Kind::Window(ty))));
        let hit = self.boolean(f, &c.body)?;
        self.s.locals.pop();
        self.s.trace.push(format!("any={hit}"));
        Ok(Val::Bool(hit))
    }

    pub(super) fn window_eq(&mut self, key: &str, ty: &str, b: &syn::ExprBinary) -> Run {
        let Expr::Lit(l) = &*b.right else {
            return unknown(b.span(), "WINDOW_COMPARISON");
        };
        let Lit::ByteStr(bytes) = &l.lit else {
            return unknown(b.span(), "WINDOW_COMPARISON");
        };
        if ty != "u8" || !matches!(b.op, BinOp::Eq(_) | BinOp::Ne(_)) {
            return unknown(b.span(), "WINDOW_COMPARISON");
        }
        let data = bytes.value();
        let mut equal = Num::len(key).narrowed(&self.s).low == data.len() as i128;
        if equal {
            for (i, b) in data.into_iter().enumerate() {
                self.tick(l.span())?;
                let byte = Num::byte(key, &Num::constant(i as i128), &self.s);
                if self.compare(&byte, &Num::constant(b.into()), l.span())? != Equal {
                    equal = false;
                    break;
                }
            }
        }
        Ok(Val::Bool(equal == matches!(b.op, BinOp::Eq(_))))
    }
}
