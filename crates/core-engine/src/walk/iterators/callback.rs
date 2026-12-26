//! Read-only callbacks. Bind captures at construction, before finding out
//! whether the consumer ever requests an element.
use super::*;
use syn::visit::{self, Visit};

#[derive(Clone)]
pub(super) struct Callback {
    body: ExprClosure,
    bindings: Vec<(String, Val)>,
    owned: Option<Val>,
}

#[derive(Default)]
struct Reads {
    names: BTreeSet<String>,
    bound: BTreeSet<String>,
    projected: BTreeSet<String>,
    invalid: bool,
}
impl<'ast> Visit<'ast> for Reads {
    fn visit_local(&mut self, l: &'ast syn::Local) {
        // A bare wildcard place does not cause a capture in Rust 2021.
        if matches!(&l.pat, Pat::Wild(_))
            && l.init
                .as_ref()
                .is_some_and(|init| init.diverge.is_none() && matches!(&*init.expr, Expr::Path(_)))
        {
            return;
        }
        visit::visit_local(self, l)
    }
    fn visit_pat_ident(&mut self, p: &'ast syn::PatIdent) {
        self.bound.insert(p.ident.to_string());
        visit::visit_pat_ident(self, p)
    }
    fn visit_expr_path(&mut self, p: &'ast syn::ExprPath) {
        if let Some(id) = p.path.get_ident() {
            self.names.insert(id.to_string());
        }
    }
    fn visit_expr(&mut self, e: &'ast Expr) {
        match e {
            Expr::Assign(_)
            | Expr::Closure(_)
            | Expr::Try(_)
            | Expr::Async(_)
            | Expr::Break(_)
            | Expr::Continue(_) => self.invalid = true,
            Expr::Reference(r) if r.mutability.is_some() => self.invalid = true,
            Expr::Binary(b) if sums::compound_assignment(&b.op) => self.invalid = true,
            Expr::Field(p) => {
                let mut part = Reads::default();
                part.visit_expr(&p.base);
                self.projected.extend(part.names);
            }
            _ => (),
        }
        visit::visit_expr(self, e)
    }
    fn visit_macro(&mut self, m: &'ast syn::Macro) {
        if m.path.is_ident("matches") {
            if let Ok(test) = m.parse_body::<WindowTest>() {
                self.visit_expr(&test.subject);
                self.visit_pat(&test.pattern);
                self.visit_expr(&test.guard);
                return;
            }
        }
        if m.path.is_ident("vec") {
            let tokens = &m.tokens;
            if let Ok(value) = syn::parse2::<Expr>(quote::quote!([#tokens])) {
                self.visit_expr(&value);
                return;
            }
        }
        // Do not miss a moved capture inside opaque token trees.
        if !(m.path.is_ident("panic")
            && (m.tokens.is_empty()
                || m.parse_body::<syn::LitStr>()
                    .is_ok_and(|s| !s.value().contains(['{', '}']))))
        {
            self.invalid = true;
        }
    }
}

pub(super) fn primitive(v: &Val) -> bool {
    matches!(
        v,
        Val::Unit
            | Val::Bool(_)
            | Val::Int(_)
            | Val::Char(..)
            | Val::Text(_)
            | Val::StrArg(_)
            | Val::Slice(..)
    ) || matches!(v, Val::Sum(_,inner) if primitive(inner))
}

impl Machine<'_> {
    pub(super) fn callback(&mut self, arg: &Expr, arity: usize) -> Run<Callback> {
        let Expr::Closure(c) = arg else {
            return unknown(arg.span(), "ITERATOR_CLOSURE");
        };
        let mut body = c.clone();
        let moving = body.capture.take().is_some();
        closure(&Expr::Closure(body.clone()), arity)?;
        let mut reads = Reads::default();
        reads.visit_expr(&body.body);
        if reads.invalid {
            return unknown(arg.span(), "ITERATOR_CAPTURE");
        }
        let mut params = Reads::default();
        for p in &body.inputs {
            params.visit_pat(p)
        }
        let mut bindings = vec![];
        let mut owned = None;
        for name in reads.names.difference(&params.bound) {
            let Some(slot) = self.local(name) else {
                continue;
            };
            if reads.bound.contains(name) {
                return unknown(arg.span(), "ITERATOR_SHADOW");
            }
            let val = self.s.locals[slot].1.clone();
            let view = match &val {
                _ if primitive(&val) => val.clone(),
                Val::Sequence(i, _) => Val::View(*i, self.s.sequences[*i].revision),
                Val::View(..) | Val::Window(..) => val.clone(),
                Val::Data(i) | Val::Loan(i) => Val::Loan(*i),
                Val::Own(i) if moving => Val::Ref(*i),
                _ => return unknown(arg.span(), "ITERATOR_CAPTURE"),
            };
            if moving && self.movable(&val) {
                // Rust does not specify the order of multiple captured drops.
                if owned.is_some() || reads.projected.contains(name) {
                    return unknown(arg.span(), "ITERATOR_CAPTURE_ORDER");
                }
                owned = Some(std::mem::replace(&mut self.s.locals[slot].1, Val::Moved));
            }
            bindings.push((name.clone(), view));
        }
        Ok(Callback {
            body,
            bindings,
            owned,
        })
    }

    pub(super) fn bind_item(&mut self, p: &Pat, v: Val) -> Run<()> {
        match (p, v) {
            (Pat::Wild(_), _) => Ok(()),
            (Pat::Reference(r), v) if r.mutability.is_none() => self.bind_item(&r.pat, v),
            (Pat::Tuple(t), Val::Indexed(pair)) if t.elems.len() == 2 => {
                self.bind_item(&t.elems[0], Val::Int(pair.0))?;
                self.bind_item(&t.elems[1], pair.1)
            }
            (p, v) => {
                self.s.locals.push((binding(p)?, v));
                Ok(())
            }
        }
    }
    pub(super) fn apply_callback(&mut self, f: &Function, cb: &Callback, args: Vec<Val>) -> Run {
        let effects = self.s.before_iteration();
        let base = self.s.locals.len();
        let temps = self.s.temps.len();
        let old = self.s.owner_floor;
        let insertion = self.s.insertion.take();
        self.s.owner_floor = base;
        self.s.locals.extend(cb.bindings.clone());
        for (p, a) in cb.body.inputs.iter().zip(args) {
            self.bind_item(p, a)?
        }
        let at = cb.body.span();
        let value = match self.eval(f, &cb.body.body) {
            Ok(v) | Err(Signal::Return(v)) => v,
            Err(s) => return Err(s),
        };
        self.end_temps(temps, at)?;
        if !primitive(&value) || !self.s.locals[base..].starts_with(&cb.bindings) {
            return unknown(at, "ITERATOR_CALLBACK_RESULT");
        }
        self.cleanup(base, at)?;
        if !self.s.preserves(&effects) {
            return unknown(at, "ITERATOR_CAPTURE");
        }
        self.s.owner_floor = old;
        self.s.insertion = insertion;
        Ok(value)
    }
    pub(super) fn drop_callback(&mut self, cb: Callback, at: Span) -> Run<()> {
        if let Some(v) = cb.owned {
            self.dispose(v, at)?;
        }
        Ok(())
    }
}

// A fixed-width slice pattern and an ordinary expression guard. No wildcard
// rest, overloaded comparison, or tokens silently discarded after the guard.
struct WindowTest {
    subject: Expr,
    pattern: Pat,
    guard: Expr,
}
impl syn::parse::Parse for WindowTest {
    fn parse(p: syn::parse::ParseStream<'_>) -> syn::Result<Self> {
        let subject = p.parse()?;
        p.parse::<syn::Token![,]>()?;
        let pattern = Pat::parse_single(p)?;
        p.parse::<syn::Token![if]>()?;
        let guard = p.parse()?;
        let _ = p.parse::<Option<syn::Token![,]>>()?;
        Ok(Self {
            subject,
            pattern,
            guard,
        })
    }
}
impl Machine<'_> {
    pub(in crate::walk) fn window_matches(&mut self, f: &Function, m: &syn::Macro) -> Run {
        let at = m.span();
        let Ok(WindowTest {
            subject,
            pattern: Pat::Slice(pat),
            guard,
        }) = m.parse_body::<WindowTest>()
        else {
            return unknown(at, "WINDOW_PATTERN");
        };
        let Val::Slice(key, Kind::Window(ty)) = self.eval(f, &subject)? else {
            return unknown(at, "WINDOW_PATTERN");
        };
        let len = Num::len(&key).narrowed(&self.s);
        if !len.exact() || pat.elems.len() as i128 != len.low {
            return unknown(at, "WINDOW_PATTERN");
        }
        let base = self.s.locals.len();
        for (i, p) in pat.elems.iter().enumerate() {
            // A matches! arm may be refutable even when syn represents all
            // its elements as PatIdent. In particular a visible constant
            // (including an import alias) tests the element before the guard.
            // Only accept fresh bindings and wildcards in this subset.
            let mut inner = p;
            while let Pat::Reference(r) = inner {
                inner = &r.pat;
            }
            if let Pat::Ident(name) = inner {
                let scope = &self.program.scopes[&f.module];
                let path = syn::Path::from(name.ident.clone());
                if scope.aliases.contains_key(&name.ident.to_string())
                    || !matches!(
                        self.program.resolve(&f.module, &path),
                        Err("UNRESOLVED_CALL")
                    )
                {
                    return unknown(p.span(), "WINDOW_PATTERN");
                }
            } else if !matches!(inner, Pat::Wild(_)) {
                return unknown(p.span(), "WINDOW_PATTERN");
            }
            let n = Num::element(&ty, &key, &Num::constant(i as i128), &self.s);
            self.bind_item(p, Val::Int(n))?;
        }
        let b = self.condition(f, &guard)?;
        self.cleanup(base, at)?;
        Ok(Val::Bool(b))
    }
}

impl Callback {
    pub(super) fn owns_capture(&self) -> bool {
        self.owned.is_some()
    }
}
