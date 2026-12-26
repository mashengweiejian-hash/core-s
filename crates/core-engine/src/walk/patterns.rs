//! Finite alternatives. No binding is installed until all tests of that
//! alternative succeed. The caller owns the lifetime of each arm's bindings.
use super::*;
use syn::{BinOp, Lit, Pat, UnOp};

enum Test {
    Any,
    Bind(String),
    Int(i128),
    Bool(bool),
    Tag(String, String),
    Unit,
    Sum(&'static str, Box<Test>),
    EnvPair(Box<[Test; 2]>),
}

impl Test {
    fn binding(&self) -> Option<&str> {
        match self {
            Self::Bind(k) => Some(k),
            Self::Sum(_, t) => t.binding(),
            Self::EnvPair(t) => t[0].binding().or_else(|| t[1].binding()),
            _ => None,
        }
    }

    // Guards and partial payload tests cannot discharge coverage by themselves.
    fn covers(&self, key: &str) -> bool {
        match self {
            Self::Any | Self::Bind(_) => true,
            Self::Bool(b) => key == b.to_string(),
            Self::Tag(_, tag) => key == tag,
            Self::Sum(tag, payload) => {
                *tag == key && matches!(**payload, Self::Any | Self::Bind(_) | Self::Unit)
            }
            _ => false,
        }
    }
}

fn pure(e: &Expr) -> bool {
    match e {
        Expr::Paren(p) => pure(&p.expr),
        Expr::Path(p) => p.qself.is_none(),
        Expr::Field(p) => pure(&p.base),
        Expr::Lit(l) => matches!(l.lit, Lit::Int(_) | Lit::Byte(_) | Lit::Bool(_)),
        Expr::Unary(u) => matches!(u.op, UnOp::Not(_)) && pure(&u.expr),
        Expr::Binary(b) => {
            matches!(
                b.op,
                BinOp::And(_)
                    | BinOp::Or(_)
                    | BinOp::Eq(_)
                    | BinOp::Ne(_)
                    | BinOp::Lt(_)
                    | BinOp::Le(_)
                    | BinOp::Gt(_)
                    | BinOp::Ge(_)
            ) && pure(&b.left)
                && pure(&b.right)
        }
        // Method dispatch still has to pass the receiver-specific evaluator.
        Expr::MethodCall(m) => {
            m.args.is_empty()
                && m.turbofish.is_none()
                && matches!(
                    m.method.to_string().as_str(),
                    "len" | "is_empty" | "is_some" | "is_none" | "is_ok" | "is_err"
                )
                && pure(&m.receiver)
        }
        _ => false,
    }
}

pub(super) struct Patterns(Vec<Test>);

impl Index {
    fn path_test(&self, f: &Function, p: &syn::Path, allow_bind: bool) -> Run<Test> {
        if self.environment_symbol(&f.module, p) == Some("NotPresent") {
            return Ok(Test::Sum("NotPresent", Box::new(Test::Unit)));
        }
        let id = match self.resolve(&f.module, p) {
            Ok(id) => id,
            Err("UNRESOLVED_CALL") if allow_bind && p.get_ident().is_some() => {
                let key = p.get_ident().unwrap().to_string();
                if !self.scopes[&f.module].aliases.contains_key(&key) {
                    return Ok(Test::Bind(key));
                }
                return unknown(p.span(), "MATCH_BINDING");
            }
            _ => return unknown(p.span(), "MATCH_PATH"),
        };
        if id == "::Option::None" {
            return Ok(Test::Sum("None", Box::new(Test::Unit)));
        }
        if let Some((ty, tag)) = self.variant(&id) {
            return Ok(Test::Tag(ty.into(), tag.into()));
        }
        if let Some((_, k)) = self.constants.get(&id) {
            return Ok(Test::Int(*k));
        }
        unknown(p.span(), "MATCH_PATH")
    }

    fn test(&self, f: &Function, p: &Pat, inner: bool) -> Run<Test> {
        match p {
            Pat::Wild(_) => Ok(Test::Any),
            // `mut x` owns a local copy. Only `ref` and `ref mut` introduce
            // aliases. Rustc checks that or-patterns agree on binding modes.
            Pat::Ident(i) if i.by_ref.is_none() && i.subpat.is_none() => {
                self.path_test(f, &syn::Path::from(i.ident.clone()), true)
            }
            Pat::Path(p) if p.qself.is_none() => self.path_test(f, &p.path, false),
            Pat::Lit(l) => match &l.lit {
                Lit::Bool(b) => Ok(Test::Bool(b.value)),
                Lit::Int(n) => n
                    .base10_parse()
                    .map(Test::Int)
                    .map_err(|_| Signal::Stop("UNKNOWN", "LARGE_INTEGER", p.span())),
                Lit::Byte(b) => Ok(Test::Int(b.value().into())),
                _ => unknown(p.span(), "MATCH_LITERAL"),
            },
            Pat::Tuple(t) if inner && t.elems.is_empty() => Ok(Test::Unit),
            Pat::Tuple(t) if self.rules == Rules::V06 && !inner && t.elems.len() == 2 => {
                Ok(Test::EnvPair(Box::new([
                    self.test(f, &t.elems[0], false)?,
                    self.test(f, &t.elems[1], false)?,
                ])))
            }
            Pat::TupleStruct(t)
                if t.qself.is_none()
                    && t.elems.len() == 1
                    && self.environment_symbol(&f.module, &t.path) == Some("NotUnicode") =>
            {
                Ok(Test::Sum(
                    "NotUnicode",
                    Box::new(self.test(f, &t.elems[0], true)?),
                ))
            }
            Pat::TupleStruct(t) if !inner && t.qself.is_none() && t.elems.len() == 1 => {
                let tag = match self.resolve(&f.module, &t.path).as_deref() {
                    Ok("::Option::Some") => "Some",
                    Ok("::Result::Ok") => "Ok",
                    Ok("::Result::Err") => "Err",
                    _ => return unknown(p.span(), "MATCH_VARIANT"),
                };
                Ok(Test::Sum(tag, Box::new(self.test(f, &t.elems[0], true)?)))
            }
            _ => unknown(p.span(), "MATCH_PATTERN"),
        }
    }

    pub(super) fn alternatives(&self, f: &Function, p: &Pat) -> Run<Patterns> {
        let Pat::Or(or) = p else {
            return Ok(Patterns(vec![self.test(f, p, false)?]));
        };
        if or.cases.is_empty() || or.cases.len() > 16 {
            return unknown(p.span(), "MATCH_LIMIT");
        }
        let tests = or
            .cases
            .iter()
            .map(|x| self.test(f, x, false))
            .collect::<Run<Vec<_>>>()?;
        if tests.iter().any(|x| x.binding() != tests[0].binding()) {
            return unknown(p.span(), "MATCH_BINDING");
        }
        Ok(Patterns(tests))
    }

    pub(super) fn match_plan(
        &self,
        f: &Function,
        e: &syn::ExprMatch,
        v: &Val,
    ) -> Run<Vec<Patterns>> {
        let at = e.span();
        if e.arms.len() > 64 {
            return unknown(at, "MATCH_LIMIT");
        }
        let mut plans = vec![];
        for arm in &e.arms {
            if arm.guard.as_ref().is_some_and(|(_, g)| !pure(g)) {
                return unknown(arm.span(), "MATCH_GUARD");
            }
            plans.push(self.alternatives(f, &arm.pat)?);
        }
        let covered = |key: &str| {
            e.arms.iter().zip(&plans).any(|(arm, tests)| {
                arm.guard.is_none() && tests.0.iter().any(|test| test.covers(key))
            })
        };
        let complete = match v {
            Val::Tag(id, _) => self
                .enums
                .get(id)
                .is_some_and(|tags| tags.iter().all(|t| covered(t))),
            // Every observation is enumerated and tested in source order.
            // If no arm matches a case, switch returns MATCH_DOMAIN.
            Val::EnvPair(_) | Val::Sum("NotUnicode" | "NotPresent", _) => true,
            _ if v.environment_result() => true,
            Val::Sum("Some" | "None", _) => covered("Some") && covered("None"),
            Val::Sum("Ok" | "Err", _) => covered("Ok") && covered("Err"),
            Val::Bool(_) => covered("true") && covered("false"),
            Val::Int(_) => covered("*"),
            _ => false,
        };
        if !complete {
            return unknown(at, "MATCH_DOMAIN");
        }
        Ok(plans)
    }
}

impl Machine<'_> {
    fn hit(&mut self, t: &Test, v: &Val, at: Span) -> Run<bool> {
        self.tick(at)?;
        if matches!(v, Val::Own(_) | Val::Ref(_) | Val::Record(_) | Val::Moved) {
            return unknown(at, "RESOURCE_PATTERN");
        }
        match (t, v) {
            (Test::Any, _) => Ok(true),
            (Test::Bind(k), _) => {
                self.s.locals.push((k.clone(), v.clone()));
                Ok(true)
            }
            (Test::Int(k), Val::Int(n)) => Ok(self.compare(n, &Num::constant(*k), at)?.is_eq()),
            (Test::Bool(x), Val::Bool(y)) => Ok(x == y),
            (Test::Unit, Val::Unit | Val::Env(environment::Content::Absent)) => Ok(true),
            (Test::EnvPair(t), Val::EnvPair(v)) => {
                Ok(self.hit(&t[0], &v[0], at)? && self.hit(&t[1], &v[1], at)?)
            }
            (Test::Tag(id, x), Val::Tag(ty, y)) if id == ty => Ok(x == y),
            (Test::Sum(tag, test), Val::Sum(actual, value)) => {
                if tag != actual {
                    return Ok(false);
                }
                self.hit(test, value, at)
            }
            _ => unknown(at, "MATCH_TYPE"),
        }
    }

    pub(super) fn select(&mut self, tests: &Patterns, v: &Val, at: Span) -> Run<bool> {
        for test in &tests.0 {
            let base = self.s.locals.len();
            if self.hit(test, v, at)? {
                return Ok(true);
            }
            // A successful first component may have introduced bindings.
            self.s.locals.truncate(base);
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn guard_whitelist_is_structural_even_under_short_circuit() {
        for code in [
            "n > 0 && n < 10",
            "flag || !blocked",
            "x.is_none()",
            "limit > s.len()",
        ] {
            assert!(pure(&syn::parse_str(code).unwrap()), "{code}");
        }
        for code in [
            "false && touch()",
            "true || { x = false; x }",
            "a.pop().is_some()",
            "x.unwrap()",
            "n + 1 > 5",
            "panic!()",
            "p.run()?",
        ] {
            assert!(!pure(&syn::parse_str(code).unwrap()), "{code}");
        }
    }

    #[test]
    fn partial_payload_does_not_cover_a_variant() {
        let partial = Test::Sum("Ok", Box::new(Test::Int(1)));
        assert!(!partial.covers("Ok"));
        let all = Test::Sum("Ok", Box::new(Test::Bind("item".into())));
        assert!(all.covers("Ok"));
        assert!(!all.covers("Err"));
    }
}
