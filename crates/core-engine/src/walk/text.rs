//! Read-only text. Iterator summaries check the closure for one arbitrary
//! line or token, including its empty case. No writes, escaping references or
//! user callbacks are allowed, so the invariant is identical on every step.
use super::*;
use syn::{BinOp, ExprMethodCall, Pat, Stmt};

#[derive(Clone, Debug, PartialEq)]
pub(super) enum Iter {
    Lines,
    Words,
    Found,
    Optional,
}

#[derive(Clone, Copy, PartialEq)]
enum Sort {
    Text,
    Words,
    Bool,
    OptionalWords,
    Next,
}

impl Machine<'_> {
    fn test_text(&mut self, a: &Option<String>, b: &Option<String>, op: &str, at: Span) -> Run {
        if !matches!(
            op,
            "starts_with" | "ends_with" | "eq_ignore_ascii_case" | "contains"
        ) {
            return unknown(at, "STRING_METHOD");
        }
        let (Some(a), Some(b)) = (a, b) else {
            return Ok(Val::Bool(self.uncertain("text-compare")?));
        };
        Ok(Val::Bool(match op {
            "starts_with" => a.starts_with(b),
            "ends_with" => a.ends_with(b),
            "eq_ignore_ascii_case" => a.eq_ignore_ascii_case(b),
            _ => a.contains(b),
        }))
    }
    pub(super) fn text_method(&mut self, f: &Function, m: &ExprMethodCall, receiver: Val) -> Run {
        let at = m.span();
        let op = m.method.to_string();
        match (receiver, op.as_str(), m.args.len()) {
            (Val::Text(t), "len", 0) => Ok(Val::Int(match t {
                Some(t) => Num::constant(t.len() as i128).typed("usize"),
                None => Num::len(&self.s.domain.fresh("text")),
            })),
            (Val::Text(t), "is_empty", 0) => Ok(Val::Bool(match t {
                Some(s) => s.is_empty(),
                None => self.uncertain("text-empty")?,
            })),
            (Val::Text(t), "trim" | "trim_start" | "trim_end", 0) => Ok(Val::Text(t.map(|s| {
                match op.as_str() {
                    "trim_start" => s.trim_start(),
                    "trim_end" => s.trim_end(),
                    _ => s.trim(),
                }
                .to_owned()
            }))),
            (Val::Text(_), "lines", 0) => Ok(Val::Words(Iter::Lines)),
            (Val::Text(_), "split_ascii_whitespace" | "split_whitespace", 0) => {
                Ok(Val::Words(Iter::Words))
            }
            (Val::Text(t), _, 1) => {
                let arg = match self.eval(f, &m.args[0])? {
                    Val::Text(v) => v,
                    Val::StrArg(_) => None,
                    _ => return unknown(at, "STRING_ARGUMENT"),
                };
                self.test_text(&t, &arg, &op, at)
            }
            (Val::Words(Iter::Lines), "find_map", 1) => {
                self.text_closure(&m.args[0], Sort::OptionalWords)?;
                Ok(Val::Words(Iter::Found))
            }
            (Val::Words(Iter::Found), "into_iter", 0) => Ok(Val::Words(Iter::Optional)),
            (Val::Words(Iter::Optional), "flatten", 0) => Ok(Val::Words(Iter::Words)),
            _ => unknown(at, "TEXT_ITERATOR"),
        }
    }
    pub(super) fn text_any(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        if m.args.len() != 1
            || !matches!(
                self.eval(f, &m.receiver)?,
                Val::Words(Iter::Words | Iter::Lines)
            )
        {
            return unknown(m.span(), "ITERATOR_CHAIN");
        }
        self.text_closure(&m.args[0], Sort::Bool)?;
        Ok(Val::Bool(self.uncertain("any")?))
    }
    fn text_closure(&mut self, arg: &Expr, expected: Sort) -> Run<()> {
        let c = iterators::closure(arg, 1)?;
        let mut scope = BTreeMap::from([(iterators::binding(&c.inputs[0])?, Sort::Text)]);
        if self.text_sort(&c.body, &mut scope, expected == Sort::OptionalWords)? != expected {
            return unknown(arg.span(), "TEXT_CLOSURE_RESULT");
        }
        Ok(())
    }
    fn text_sort(
        &mut self,
        e: &Expr,
        vars: &mut BTreeMap<String, Sort>,
        fallible: bool,
    ) -> Run<Sort> {
        use Sort::*;
        self.tick(e.span())?;
        let reason = Signal::Stop("UNKNOWN", "TEXT_CLOSURE", e.span());
        match e {
            Expr::Path(p) if p.qself.is_none() => {
                let id = p
                    .path
                    .get_ident()
                    .ok_or(Signal::Stop("UNKNOWN", "TEXT_PATH", e.span()))?
                    .to_string();
                if let Some(s) = vars.get(&id) {
                    return Ok(*s);
                }
                if self
                    .local(&id)
                    .is_some_and(|i| matches!(self.s.locals[i].1, Val::Text(_) | Val::StrArg(_)))
                {
                    return Ok(Text);
                }
            }
            Expr::Lit(l) if matches!(l.lit, syn::Lit::Str(_)) => return Ok(Text),
            Expr::Block(b) if b.label.is_none() => {
                let mut inner = vars.clone();
                let Some((Stmt::Expr(tail, None), rest)) = b.block.stmts.split_last() else {
                    return Err(reason);
                };
                for st in rest {
                    let Stmt::Local(l) = st else {
                        return Err(reason);
                    };
                    let Pat::Ident(p) = &l.pat else {
                        return Err(reason);
                    };
                    let Some(init) = &l.init else {
                        return Err(reason);
                    };
                    if p.by_ref.is_some() || p.subpat.is_some() || init.diverge.is_some() {
                        return Err(reason);
                    }
                    let value = self.text_sort(&init.expr, &mut inner, fallible)?;
                    inner.insert(p.ident.to_string(), value);
                }
                return self.text_sort(tail, &mut inner, fallible);
            }
            Expr::Paren(p) => return self.text_sort(&p.expr, vars, fallible),
            Expr::Try(t) if fallible && self.text_sort(&t.expr, vars, fallible)? == Next => {
                return Ok(Text)
            }
            Expr::Binary(b)
                if matches!(b.op, BinOp::Eq(_) | BinOp::Ne(_))
                    && self.text_sort(&b.left, vars, fallible)? == Text
                    && self.text_sort(&b.right, vars, fallible)? == Text =>
            {
                return Ok(Bool)
            }
            Expr::MethodCall(m) if m.turbofish.is_none() && m.args.len() <= 1 => {
                let receiver = self.text_sort(&m.receiver, vars, fallible)?;
                let param = m
                    .args
                    .first()
                    .map(|v| self.text_sort(v, vars, fallible))
                    .transpose()?;
                match (receiver, m.method.to_string().as_str(), param) {
                    (Text, "split_whitespace" | "split_ascii_whitespace", None) => {
                        return Ok(Words)
                    }
                    (Words, "next", None) => return Ok(Next),
                    (Text, "eq_ignore_ascii_case" | "starts_with" | "ends_with", Some(Text)) => {
                        return Ok(Bool)
                    }
                    (Bool, "then_some", Some(Words)) => return Ok(OptionalWords),
                    _ => (),
                }
            }
            _ => (),
        }
        Err(reason)
    }
}
