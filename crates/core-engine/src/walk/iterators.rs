//! The slice identity comes from a borrowed primitive input. Never select
//! an iterator summary by method name alone, or silently auto-coerce arrays.
use super::*;
use syn::{ExprClosure, ExprMethodCall, Pat};

#[derive(Clone, Debug, PartialEq)]
pub(super) enum Kind {
    Array,
    Bytes,
    Integer(String),
    Window(String),
}

impl Kind {
    pub(super) fn element(t: &Type, rules: Rules) -> Option<Self> {
        let Type::Path(p) = t else { return None };
        let ty = p.path.get_ident()?.to_string();
        if ty == "u8" {
            Some(Self::Bytes)
        } else if rules.supports_v3() && p.qself.is_none() {
            Num::named(&ty, "")?;
            Some(Self::Integer(ty))
        } else {
            None
        }
    }
    pub(super) fn ty(&self) -> &str {
        match self {
            Self::Array | Self::Bytes => "u8",
            Self::Integer(t) | Self::Window(t) => t,
        }
    }
}

pub(super) fn closure(e: &Expr, n: usize) -> Run<&ExprClosure> {
    if let Expr::Closure(c) = e {
        if c.inputs.len() == n
            && c.asyncness.is_none()
            && c.capture.is_none()
            && c.movability.is_none()
            && c.lifetimes.is_none()
            && c.constness.is_none()
            && matches!(c.output, syn::ReturnType::Default)
        {
            return Ok(c);
        }
    }
    unknown(e.span(), "ITERATOR_CLOSURE")
}

pub(super) fn binding(p: &Pat) -> Run<String> {
    if let Pat::Ident(i) = p {
        if i.mutability.is_none()
            && i.by_ref.is_none()
            && i.subpat.is_none()
            && !i.ident.to_string().starts_with("r#")
        {
            return Ok(i.ident.to_string());
        }
    }
    unknown(p.span(), "ITERATOR_PATTERN")
}

impl Machine<'_> {
    pub(super) fn slice_source(
        &mut self,
        f: &Function,
        m: &ExprMethodCall,
        name: &str,
        arity: usize,
    ) -> Run<(String, String)> {
        if m.method != name
            || m.turbofish.is_some()
            || m.args.len() != arity
            || !matches!(&*m.receiver, Expr::Path(_))
        {
            return unknown(m.span(), "ITERATOR_CHAIN");
        }
        match self.eval(f, &m.receiver)? {
            Val::Slice(k, ty @ (Kind::Bytes | Kind::Integer(_))) => Ok((k, ty.ty().to_owned())),
            _ => unknown(m.span(), "ITERATOR_RECEIVER"),
        }
    }
}

// v0.6. Only a cursor created from a closed receiver may execute callbacks.
// The handle is linear. Adaptors own their captures, consumers borrow the
// handle, and a residual leaves it positioned *past* the failing element.
mod callback;
mod readonly;
mod traversal;
use crate::layout::Field;
use callback::Callback;
use std::cmp::Ordering::{Greater, Less};

#[derive(Clone)]
enum Backing {
    Slice(String),
    Sequence(Val),
}
#[derive(Clone)]
enum Source {
    Indices,
    Slice(String, String),
    Sequence(Val),
    Windows(Backing, String, i128),
    Text(String, Option<Vec<Val>>),
}
#[derive(Clone)]
enum Adapter {
    Map(Box<Callback>),
    Enumerate,
}
#[derive(Clone)]
pub(super) struct Cursor {
    source: Source,
    position: Num,
    end: Num,
    adapters: Vec<Adapter>,
    dropped: bool,
}

fn size(n: i128) -> Num {
    Num::constant(n).typed("usize")
}

impl Machine<'_> {
    pub(super) fn cursor_method(&self, m: &ExprMethodCall) -> bool {
        // map on Option/Result is a distinct eager operation.
        let local = self
            .slot(&m.receiver)
            .is_some_and(|i| matches!(self.s.locals[i].1, Val::Cursor(_)));
        let chain = match &*m.receiver {
            Expr::MethodCall(r) => matches!(
                r.method.to_string().as_str(),
                "iter"
                    | "windows"
                    | "take"
                    | "enumerate"
                    | "chars"
                    | "bytes"
                    | "split_whitespace"
                    | "split_ascii_whitespace"
                    | "lines"
                    | "filter"
            ),
            _ => false,
        };
        match m.method.to_string().as_str() {
            "map" if matches!(&*m.receiver, Expr::Paren(p) if matches!(&*p.expr, Expr::Range(_))) => {
                true
            }
            "map" | "take" | "enumerate" | "next" | "nth" | "fold" | "filter" | "max" | "min" => {
                local
                    || chain
                    || matches!(&*m.receiver,Expr::MethodCall(r) if r.method=="map" && self.cursor_method(r))
            }
            "any" if matches!(&*m.receiver,Expr::MethodCall(r) if r.method=="flatten") => false,
            "iter" | "windows" | "any" | "all" | "find" | "try_fold" | "chars" | "bytes" => true,
            _ => local,
        }
    }

    fn cursor(&mut self, source: Source, end: Num) -> Val {
        let id = self.s.cursors.len();
        self.s.cursors.push(Cursor {
            source,
            position: size(0),
            end,
            adapters: vec![],
            dropped: false,
        });
        Val::Cursor(id)
    }
    pub(super) fn drop_cursor(&mut self, id: usize, at: Span) -> Run<()> {
        let cursor = &mut self.s.cursors[id];
        if cursor.dropped {
            return unknown(at, "DUPLICATE_OWNER");
        }
        cursor.dropped = true;
        for op in std::mem::take(&mut cursor.adapters) {
            if let Adapter::Map(cb) = op {
                self.drop_callback(*cb, at)?;
            }
        }
        Ok(())
    }
    fn borrowed_iter(&mut self, v: Val, at: Span) -> Run {
        match v {
            Val::Slice(k, ty) => {
                let len = Num::len(&k);
                Ok(self.cursor(Source::Slice(k, ty.ty().into()), len))
            }
            Val::Sequence(_, false) | Val::View(..) => {
                let id = self.current(&v, at)?;
                let s = &self.s.sequences[id];
                if !matches!(s.element(),Some(Field::Scalar(t)) if Num::named(t,"").is_some() || t=="bool")
                {
                    return unknown(at, "ITERATOR_ELEMENT");
                }
                let source = Source::Sequence(Val::View(id, s.revision));
                Ok(self.cursor(source, s.len.clone()))
            }
            _ => unknown(at, "ITERATOR_RECEIVER"),
        }
    }

    fn validate_source(&self, id: usize, at: Span) -> Run<()> {
        match &self.s.cursors[id].source {
            Source::Sequence(view) | Source::Windows(Backing::Sequence(view), ..) => {
                self.current(view, at)?;
            }
            _ => (),
        }
        Ok(())
    }

    fn text_cursor(&mut self, v: Val, op: &str, at: Span) -> Run {
        let (literal, bytes) = match v {
            Val::StrArg(k) => (None, Some(Num::len(&k))),
            Val::Text(s) => (s, None),
            Val::Words(text::Iter::Lines | text::Iter::Words) => (None, None),
            Val::View(..) | Val::Sequence(_, false) => {
                let id = self.current(&v, at)?;
                if self.s.sequences[id].kind != Field::String {
                    return unknown(at, "ITERATOR_RECEIVER");
                }
                (None, Some(self.s.sequences[id].len.clone()))
            }
            _ => return unknown(at, "ITERATOR_RECEIVER"),
        };
        let data: Option<Vec<_>> = literal.map(|s| match op {
            "bytes" => s
                .bytes()
                .map(|b| Val::Int(Num::constant(b.into()).typed("u8")))
                .collect(),
            "chars" => s
                .chars()
                .map(|c| Val::Char(Some(c), c.len_utf8()))
                .collect(),
            "lines" => s.lines().map(|s| Val::Text(Some(s.into()))).collect(),
            "split_ascii_whitespace" => s
                .split_ascii_whitespace()
                .map(|s| Val::Text(Some(s.into())))
                .collect(),
            _ => s
                .split_whitespace()
                .map(|s| Val::Text(Some(s.into())))
                .collect(),
        });
        let end = if let Some(xs) = &data {
            size(xs.len() as i128)
        } else {
            self.s.approximate = true;
            let count = Num::len(&self.s.domain.fresh("text-items"));
            if let Some(n) = bytes {
                if op == "bytes" {
                    n
                } else {
                    let (x, y) = self.points(&count, &n, at)?;
                    self.s
                        .domain
                        .restrict(x, y, (-(isize::MAX as i128), 0))
                        .map_err(|e| Signal::Stop("UNKNOWN", e, at))?;
                    count
                }
            } else {
                count
            }
        };
        Ok(self.cursor(Source::Text(op.into(), data), end))
    }
    fn iter_source(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        let at = m.span();
        if m.method == "windows" {
            let (backing, ty, width, len) = if let Some(v) = self.sequence_place(&m.receiver) {
                if !matches!(v, Val::Sequence(_, false) | Val::View(..)) || m.args.len() != 1 {
                    return unknown(at, "ITERATOR_RECEIVER");
                }
                let id = self.current(&v, at)?;
                let seq = &self.s.sequences[id];
                let Some(Field::Scalar(t)) = seq.element() else {
                    return unknown(at, "ITERATOR_ELEMENT");
                };
                if Num::named(t, "").is_none() {
                    return unknown(at, "ITERATOR_ELEMENT");
                }
                let backing = Backing::Sequence(Val::View(id, seq.revision));
                let (ty, len) = (t.clone(), seq.len.clone());
                (backing, ty, self.window_width(f, &m.args[0])?, len)
            } else {
                let (key, ty, width) = self.window_source(f, m)?;
                let len = Num::len(&key);
                (Backing::Slice(key), ty, width, len)
            };
            let count = if self.compare(&len, &size(width), at)? == Less {
                size(0)
            } else {
                let Val::Int(n) =
                    self.integer(&len, &size(width - 1), &syn::parse_quote!(-), at)?
                else {
                    return unknown(at, "WINDOW_WIDTH");
                };
                n
            };
            return Ok(self.cursor(Source::Windows(backing, ty, width), count));
        }
        if !m.args.is_empty() {
            return unknown(at, "ITERATOR_CHAIN");
        }
        let v = if let Some(v) = self.sequence_place(&m.receiver) {
            v
        } else {
            self.eval(f, &m.receiver)?
        };
        if m.method == "iter" {
            self.borrowed_iter(v, at)
        } else {
            self.text_cursor(v, &m.method.to_string(), at)
        }
    }
    fn receiver_cursor(&mut self, f: &Function, e: &Expr) -> Run<usize> {
        let v = match e {
            Expr::Paren(p) if matches!(&*p.expr, Expr::Range(_)) => {
                let Expr::Range(r) = &*p.expr else {
                    unreachable!()
                };
                let (Some(lo), Some(hi), syn::RangeLimits::HalfOpen(_)) =
                    (&r.start, &r.end, &r.limits)
                else {
                    return unknown(e.span(), "ITERATOR_RANGE");
                };
                // The cursor position and the item coincide only for a zero origin.
                // The endpoint is evaluated once. No relationship to a collection
                // length is assumed unless the bound itself proves one.
                let Val::Int(start) = self.eval(f, lo)? else {
                    return unknown(e.span(), "ITERATOR_RANGE");
                };
                let Val::Int(end) = self.eval(f, hi)? else {
                    return unknown(e.span(), "ITERATOR_RANGE");
                };
                let word = (0, usize::MAX as i128);
                if !start.exact()
                    || start.low != 0
                    || start.range_width().or(end.range_width()) != Some(word)
                    || end.low < 0
                    || end.high > word.1
                {
                    return unknown(e.span(), "ITERATOR_RANGE");
                }
                self.cursor(Source::Indices, end.typed("usize"))
            }
            Expr::MethodCall(m)
                if matches!(
                    m.method.to_string().as_str(),
                    "lines" | "split_ascii_whitespace" | "split_whitespace"
                ) && m.turbofish.is_none() =>
            {
                self.iter_source(f, m)?
            }
            _ => self.eval(f, e)?,
        };
        match v {
            Val::Cursor(id) if !self.s.cursors[id].dropped => Ok(id),
            Val::Words(text::Iter::Words | text::Iter::Lines) => {
                let Val::Cursor(id) = self.text_cursor(v, "words", e.span())? else {
                    unreachable!()
                };
                Ok(id)
            }
            _ => unknown(e.span(), "ITERATOR_CHAIN"),
        }
    }

    pub(super) fn iterator_call(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        let op = m.method.to_string();
        let at = m.span();
        if self.program.rules.supports_v8() && op == "any" && m.args.len() == 1 {
            if let Expr::MethodCall(rev) = &*m.receiver {
                if rev.method == "rev" {
                    return self.reverse_any(f, rev, &m.args[0], at);
                }
            }
        }
        let adapt = matches!(op.as_str(), "map" | "enumerate" | "take");
        if matches!(op.as_str(), "iter" | "windows" | "chars" | "bytes") {
            return self.iter_source(f, m);
        }
        if matches!(op.as_str(), "min" | "max") && m.args.is_empty() {
            // Iterator::max/min consume even a stored iterator. Captures are
            // destroyed inside this call, before the next operand is evaluated.
            let id = self.receiver_cursor(f, &m.receiver)?;
            self.validate_source(id, at)?;
            let value = self.extremum(f, id, op == "max", at)?;
            self.drop_cursor(id, at)?;
            return Ok(value);
        }
        if !adapt && !matches!(op.as_str(), "all" | "any" | "find" | "try_fold" | "next") {
            return unknown(at, "ITERATOR_CHAIN");
        }
        let stored = self
            .slot(&m.receiver)
            .and_then(|i| match self.s.locals[i].1 {
                Val::Cursor(id) => Some(id),
                _ => None,
            });
        let id = match (stored, adapt) {
            (Some(id), false) => id,
            _ => self.receiver_cursor(f, &m.receiver)?,
        };
        self.validate_source(id, at)?;
        if adapt {
            if self.s.cursors[id].position != size(0) {
                return unknown(at, "ITERATOR_OFFSET");
            }
            match (op.as_str(), m.args.len()) {
                ("enumerate", 0) => self.s.cursors[id].adapters.push(Adapter::Enumerate),
                ("map", 1) => {
                    let cb = self.callback(&m.args[0], 1)?;
                    self.s.cursors[id].adapters.push(Adapter::Map(Box::new(cb)));
                }
                ("take", 1) => {
                    let n = match self.index_number(f, &m.args[0]) {
                        Err(s) if s.exits_scope() => {
                            self.drop_cursor(id, at)?;
                            return Err(s);
                        }
                        other => other?,
                    };
                    let end = self.s.cursors[id].end.clone();
                    if self.compare(&n, &end, at)? == Less {
                        self.s.cursors[id].end = n
                    }
                }
                _ => return unknown(at, "ITERATOR_CHAIN"),
            }
            return Ok(Val::Cursor(id));
        }
        if stored.is_none()
            && self.s.cursors[id]
                .adapters
                .iter()
                .any(|op| matches!(op,Adapter::Map(cb) if cb.owns_capture()))
        {
            self.s.temps.push(Val::Cursor(id))
        }
        if op == "next" && m.args.is_empty() {
            return self.cursor_next(f, id, at);
        }
        let (seed, cb) = match (op.as_str(), m.args.len()) {
            ("try_fold", 2) => {
                let c = &self.s.cursors[id];
                let ty = match &c.source {
                    Source::Slice(_, t) if c.adapters.is_empty() => Some(t.clone()),
                    _ => None,
                };
                (
                    Some(self.fold_seed(f, m, ty.as_deref())?),
                    self.callback(&m.args[1], 2)?,
                )
            }
            ("any" | "all" | "find", 1) => (None, self.callback(&m.args[0], 1)?),
            _ => return unknown(at, "ITERATOR_CHAIN"),
        };
        let out = self.consume(f, id, &op, &cb, seed, at)?;
        self.drop_callback(cb, at)?;
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn integer_identity_requires_a_primitive_and_the_opt_in_rule() {
        let signed = syn::parse_quote!(i64);
        for rules in [Rules::V01, Rules::V02] {
            assert_eq!(Kind::element(&signed, rules), None);
            assert_eq!(
                Kind::element(&syn::parse_quote!(u8), rules),
                Some(Kind::Bytes)
            );
        }
        assert_eq!(
            Kind::element(&signed, Rules::V03),
            Some(Kind::Integer("i64".into()))
        );
        for ty in [
            syn::parse_quote!(local::i64),
            syn::parse_quote!(&i64),
            syn::parse_quote!(i128),
        ] {
            assert_eq!(Kind::element(&ty, Rules::V03), None);
        }
    }
}
