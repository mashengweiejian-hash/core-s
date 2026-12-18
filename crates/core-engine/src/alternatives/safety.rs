//! A deliberately small return grammar. No adapters that unwrap, replace a
//! failure by a default, ignore a failed subcall or run opaque helpers.
use super::*;
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
    BinOp, Expr, Pat, Stmt,
};

fn at(e: &Expr, start: usize) -> bool {
    matches!(e,Expr::Call(c) if c.span().byte_range().start==start)
}

struct Exit(usize, bool);
impl<'a> Visit<'a> for Exit {
    fn visit_expr_try(&mut self, e: &'a syn::ExprTry) {
        self.1 |= at(&e.expr, self.0);
        visit::visit_expr_try(self, e)
    }
    fn visit_expr_return(&mut self, e: &'a syn::ExprReturn) {
        self.1 |= e.expr.as_deref().is_some_and(|x| at(x, self.0));
        visit::visit_expr_return(self, e)
    }
    fn visit_expr_closure(&mut self, _: &'a syn::ExprClosure) {}
}

pub(super) fn forwarded(f: &Function, start: usize) -> bool {
    let mut exit = Exit(start, false);
    exit.visit_block(&f.body.block);
    exit.1 || matches!(f.body.block.stmts.last(),Some(Stmt::Expr(e,None)) if at(e,start))
}

struct Grammar<'a> {
    index: &'a Index,
    f: &'a Function,
    values: BTreeSet<String>,
}

impl Grammar<'_> {
    fn scalar(&self, e: &Expr) -> bool {
        match e {
            Expr::Path(p) => p
                .path
                .get_ident()
                .is_some_and(|n| self.values.contains(&n.to_string())),
            Expr::Field(x) => self.scalar(&x.base),
            Expr::Paren(x) => self.scalar(&x.expr),
            Expr::Try(x) => self.checked(&x.expr),
            Expr::Binary(x) => {
                matches!(
                    x.op,
                    BinOp::Add(_)
                        | BinOp::Sub(_)
                        | BinOp::Lt(_)
                        | BinOp::Le(_)
                        | BinOp::Gt(_)
                        | BinOp::Ge(_)
                        | BinOp::Eq(_)
                        | BinOp::Ne(_)
                ) && self.atom(&x.left)
                    && self.atom(&x.right)
                    && !matches!((&*x.left, &*x.right), (Expr::Lit(_), Expr::Lit(_)))
            }
            _ => false,
        }
    }
    fn atom(&self, e: &Expr) -> bool {
        matches!(e, Expr::Lit(_)) || self.scalar(e)
    }
    fn checked(&self, e: &Expr) -> bool {
        let Expr::MethodCall(m) = e else { return false };
        if m.args.len() != 1 || m.turbofish.is_some() {
            return false;
        }
        match m.method.to_string().as_str() {
            "checked_add" | "checked_sub" | "checked_mul" | "checked_div" => {
                self.scalar(&m.receiver) && self.atom(&m.args[0])
            }
            "ok_or" => self.checked(&m.receiver) && self.atom(&m.args[0]),
            _ => false,
        }
    }
    fn constructor<'a>(&self, e: &'a Expr, name: &str) -> Option<&'a Expr> {
        let Expr::Call(c) = e else { return None };
        let Expr::Path(p) = &*c.func else { return None };
        (c.args.len() == 1 && self.index.resolve(&self.f.module, &p.path).as_deref() == Ok(name))
            .then(|| &c.args[0])
    }
    fn guard(&self, i: &syn::ExprIf) -> bool {
        if i.else_branch.is_some() || !self.scalar(&i.cond) {
            return false;
        }
        let [Stmt::Expr(Expr::Return(r), _)] = &i.then_branch.stmts[..] else {
            return false;
        };
        r.expr.as_deref().is_some_and(|e|
            self.constructor(e,"::Result::Err").is_some_and(|a|self.atom(a))||
            matches!(e,Expr::Path(p) if self.index.resolve(&self.f.module,&p.path).as_deref()==Ok("::Option::None")))
    }
    fn stmt(&mut self, s: &Stmt) -> bool {
        match s {
            Stmt::Local(l) => {
                let Pat::Ident(name) = &l.pat else {
                    return false;
                };
                l.init
                    .as_ref()
                    .is_some_and(|v| v.diverge.is_none() && self.scalar(&v.expr))
                    && self.values.insert(name.ident.to_string())
            }
            Stmt::Expr(Expr::If(i), _) => self.guard(i),
            Stmt::Expr(Expr::Assign(a), _) => {
                matches!(&*a.left, Expr::Field(_)) && self.scalar(&a.left) && self.scalar(&a.right)
            }
            _ => false,
        }
    }
}

pub(super) fn transparent(index: &Index, f: &Function, fallible: bool) -> bool {
    let values = f
        .body
        .sig
        .inputs
        .iter()
        .filter_map(param)
        .filter_map(|(key, t)| {
            if let Type::Path(p) = t {
                for tag in ["Option", "Result"] {
                    if walk::plain_sum(index, f, &p.path, tag).is_some() {
                        return None;
                    }
                }
            }
            Some(key)
        })
        .collect();
    let mut g = Grammar { index, f, values };
    let Some((last, body)) = f.body.block.stmts.split_last() else {
        return false;
    };
    if !body.iter().all(|s| g.stmt(s)) {
        return false;
    }
    let value = match last {
        Stmt::Expr(Expr::Return(r), _) => r.expr.as_deref(),
        Stmt::Expr(e, None) => Some(e),
        s => return !fallible && g.stmt(s),
    };
    let Some(v) = value else { return false };
    let result = |e: &Expr| g.scalar(e) || matches!(e,Expr::Tuple(t) if t.elems.is_empty());
    if !fallible {
        return result(v);
    }
    g.checked(v)
        || ["::Result::Ok", "::Option::Some"]
            .iter()
            .any(|name| g.constructor(v, name).is_some_and(result))
}

// Insertions retain the original terminal-state proof. In the negotiated
// view also screen every visited implementation for lossy shortcuts.
#[derive(Default)]
struct Lossy(bool);
impl<'a> Visit<'a> for Lossy {
    fn visit_ident(&mut self, i: &'a syn::Ident) {
        let name = i.to_string();
        self.0 |= name.starts_with("wrapping_")
            || name.starts_with("unwrap_or")
            || name.starts_with("saturating_");
    }
}
pub(super) fn no_fallback(index: &Index, proof: &Evidence) -> bool {
    let mut lint = Lossy::default();
    for name in &proof.visited {
        let Some(f) = index.functions.get(name) else {
            return false;
        };
        lint.visit_item_fn(&f.body);
    }
    !lint.0
}
