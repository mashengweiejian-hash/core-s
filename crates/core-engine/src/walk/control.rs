use super::*;
use syn::{Pat, Stmt};

impl Machine<'_> {
    // Only continue through a total operation on a primitive copy. The
    // resulting slot carries no value, coordinate, alias or predicates.
    // Any dependence stops this path. Potential effects on other locations
    // discard the entire frame via Stop; pending siblings restart from entry.
    pub(super) fn note(&mut self, code: &'static str, reason: &'static str, span: Span) {
        let mut path = self.s.stack.clone();
        path.extend_from_slice(&self.s.trace);
        let (code, reason) = if self.s.approximate && code != "UNKNOWN" {
            ("UNKNOWN", "UNPROVEN_REACHABILITY")
        } else {
            (code, reason)
        };
        self.s.partial.push(PartialIssue {
            code,
            reason,
            at: location(&self.s.file, span),
            path,
        });
    }

    pub(super) fn block(&mut self, f: &Function, b: &syn::Block) -> Run {
        let base = self.s.locals.len();
        // Item scope covers the whole block, even uses before the declaration.
        for s in &b.stmts {
            let Stmt::Item(item) = s else { continue };
            if self.program.rules.supports_v6() {
                if let syn::Item::Const(c) = item {
                    // A block item can shadow an imported constant before
                    // its textual declaration. Never use the imported value
                    // to fold a sibling initializer in that case.
                    if self.program.scopes[&f.module]
                        .aliases
                        .contains_key(&c.ident.to_string())
                    {
                        return unknown(c.span(), "SHADOWED_CONSTANT");
                    }
                    if let Some(value) = self.program.float_constant(&f.module, c) {
                        self.s.locals.push((c.ident.to_string(), Val::Float(value)));
                        continue;
                    }
                }
            }
            return unknown(item.span(), "BLOCK_ITEM");
        }
        let result = self.statements(f, b);
        match &result {
            Ok(_) | Err(Signal::Return(_) | Signal::Break | Signal::Continue) => {
                self.cleanup(base, b.brace_token.span.close())?
            }
            _ => {}
        }
        result
    }

    fn statements(&mut self, f: &Function, b: &syn::Block) -> Run {
        for (n, s) in b.stmts.iter().enumerate() {
            if self.program.rules.supports_v5() {
                if let Some(reason) = self.program.statement_guard(f, s) {
                    return unknown(s.span(), reason);
                }
            }
            let base = self.s.temps.len();
            let result = self.statement(f, s, n + 1 == b.stmts.len());
            // Tail temporary lifetimes differ between Rust 2021 and 2024.
            // The engine has no edition tag for an isolated Unit.
            if matches!(result, Ok(Some(_))) && self.s.temps[base..].iter().any(|v| self.movable(v))
            {
                return unknown(s.span(), "TAIL_TEMPORARY");
            }
            if result.as_ref().err().is_none_or(Signal::exits_scope) {
                self.end_temps(base, s.span())?;
            }
            if let Some(value) = result? {
                return Ok(value);
            }
        }
        Ok(Val::Unit)
    }

    fn statement(&mut self, f: &Function, s: &Stmt, last: bool) -> Run<Option<Val>> {
        match s {
            Stmt::Item(syn::Item::Const(_)) if self.program.rules.supports_v6() => (),
            Stmt::Local(l) if l.attrs.is_empty() => {
                let pat = if let Pat::Type(t) = &l.pat {
                    &*t.pat
                } else {
                    &l.pat
                };
                let Some(init) = &l.init else {
                    if self.program.rules.supports_v6() {
                        if let Pat::Ident(p) = pat {
                            if p.by_ref.is_none() && p.subpat.is_none() {
                                self.s.locals.push((p.ident.to_string(), Val::Uninit));
                                return Ok(None);
                            }
                        }
                    }
                    return unknown(l.span(), "UNINITIALIZED");
                };
                if self.program.rules.supports_v6()
                    && matches!(pat, Pat::Wild(_))
                    && init.diverge.is_none()
                {
                    let base = self.s.temps.len();
                    self.discard(f, &init.expr)?;
                    if matches!(init.expr.as_ref(), Expr::Reference(_)) && self.s.temps.len() > base
                    {
                        return unknown(l.span(), "EXTENDED_TEMPORARY");
                    }
                    return Ok(None);
                }
                let v = self.eval_value(f, &init.expr, !matches!(pat, Pat::Wild(_)))?;
                if let Some((_, alt)) = &init.diverge {
                    if !matches!(v, Val::Sum(..)) {
                        return unknown(l.span(), "LET_ELSE");
                    }
                    if !self.pattern(f, &l.pat, &v)? {
                        self.eval(f, alt)?;
                        return unknown(alt.span(), "DIVERGENCE");
                    }
                    return Ok(None);
                }
                if matches!(v, Val::Ref(_) | Val::Record(_) | Val::Loan(_)) {
                    return unknown(l.span(), "STORED_ALIAS");
                }
                let (p, v) = if let Pat::Type(t) = &l.pat {
                    let mut v = v;
                    if self.program.rules.supports_v6() {
                        self.check_argument(f, &t.ty, &mut v, t.span())?;
                    }
                    let v = if let (Val::Int(num), Type::Path(ty)) = (
                        &v,
                        self.program
                            .expand_type(&f.module, &t.ty)
                            .as_ref()
                            .unwrap_or(&t.ty),
                    ) {
                        if let Some(id) = ty.path.get_ident() {
                            Val::Int(num.typed(&id.to_string()))
                        } else {
                            v
                        }
                    } else {
                        v
                    };
                    (&*t.pat, v)
                } else {
                    (&l.pat, v)
                };
                match p {
                    Pat::Ident(p)
                        if p.by_ref.is_none() && p.subpat.is_none() && p.attrs.is_empty() =>
                    {
                        let name = p.ident.to_string();
                        if let Val::Own(id) = v {
                            self.s.trace.push(format!("bind {name}=#{id}"))
                        }
                        self.s.locals.push((name, v));
                    }
                    Pat::Slice(_) | Pat::Tuple(_) if self.program.rules == Rules::V10 => {
                        self.destructure(p, v)?;
                    }
                    Pat::TupleStruct(t) if self.program.rules.supports_v6() => {
                        self.bind_copy_tuple(f, t, v)?;
                    }
                    Pat::Wild(_) => self.dispose(v, l.span())?,
                    _ => return unknown(l.span(), "PATTERN"),
                }
            }
            Stmt::Expr(e, semi) => {
                let tail = semi.is_none() && last;
                let value = self.eval_value(f, e, tail)?;
                if tail {
                    return Ok(Some(value));
                }
                self.dispose(value, e.span())?;
            }
            Stmt::Macro(m) if self.program.rules.supports_v5() && m.attrs.is_empty() => {
                let v = self.macro_value(f, &m.mac)?;
                if m.semi_token.is_none() && last {
                    return Ok(Some(v));
                }
                self.dispose(v, m.span())?;
            }
            Stmt::Macro(m)
                if (m.mac.path.is_ident("panic") && m.mac.tokens.is_empty())
                    || self.window_panic(&m.mac) =>
            {
                return self.panic_risk(m.span(), "EXPLICIT_PANIC")
            }
            _ => return unknown(s.span(), "UNSUPPORTED_STATEMENT"),
        }
        Ok(None)
    }
    pub(super) fn branch(&mut self, f: &Function, e: &syn::ExprIf) -> Run {
        let base = self.s.locals.len();
        let b = if let Expr::Let(test) = &*e.cond {
            let v = self.eval(f, &test.expr)?;
            if !matches!(v, Val::Sum(..)) {
                return unknown(test.span(), "IF_LET_TYPE");
            }
            self.pattern(f, &test.pat, &v)?
        } else {
            self.condition(f, &e.cond)?
        };
        self.s
            .trace
            .push(format!("if@{}={b}", e.span().start().line));
        if b {
            let result = self.block(f, &e.then_branch);
            if matches!(
                result,
                Ok(_) | Err(Signal::Return(_) | Signal::Break | Signal::Continue)
            ) {
                self.cleanup(base, e.span())?;
            }
            result
        } else if let Some((_, alt)) = &e.else_branch {
            self.eval(f, alt)
        } else {
            Ok(Val::Unit)
        }
    }
    fn pattern(&mut self, f: &Function, p: &Pat, v: &Val) -> Run<bool> {
        if self.program.rules.supports_v8()
            && matches!(v, Val::Sum("None", _))
            && matches!(p,Pat::TupleStruct(t) if t.path.is_ident("Some") && self.program.resolve(&f.module,&t.path).as_deref()==Ok("::Option::Some"))
        {
            return Ok(false);
        }
        if let Val::Sum("Some", payload) = v {
            if let Val::Guard(ticket) = **payload {
                // The scrutinee is consumed by eval. Bind exactly once and
                // never turn a borrowed or wildcard pattern into a move.
                let Pat::TupleStruct(t) = p else {
                    return unknown(p.span(), "GUARD_PATTERN");
                };
                if t.qself.is_some()
                    || !t.path.is_ident("Some")
                    || t.elems.len() != 1
                    || self.program.resolve(&f.module, &t.path).as_deref() != Ok("::Option::Some")
                {
                    return unknown(p.span(), "GUARD_PATTERN");
                }
                let Pat::Ident(i) = &t.elems[0] else {
                    return unknown(p.span(), "GUARD_PATTERN");
                };
                if i.by_ref.is_some() || i.subpat.is_some() || !i.attrs.is_empty() {
                    return unknown(p.span(), "GUARD_PATTERN");
                }
                self.s
                    .locals
                    .push((i.ident.to_string(), Val::Guard(ticket)));
                return Ok(true);
            }
        }
        if self.program.rules.supports_v6() && self.movable(v) {
            return unknown(p.span(), "OWNED_PATTERN");
        }
        if self.program.rules.supports_v3() {
            let alternatives = self.program.alternatives(f, p)?;
            return self.select(&alternatives, v, p.span());
        }
        match (p, v) {
            (Pat::Wild(_), _) => Ok(true),
            (Pat::Lit(l), Val::Bool(b)) => {
                if let syn::Lit::Bool(value) = &l.lit {
                    Ok(*b == value.value)
                } else {
                    unknown(p.span(), "MATCH_LITERAL")
                }
            }
            (Pat::Lit(l), Val::Int(n)) => {
                if let syn::Lit::Int(value) = &l.lit {
                    let Ok(k) = value.base10_parse::<i128>() else {
                        return unknown(p.span(), "LARGE_INTEGER");
                    };
                    let ord = self.compare(n, &Num::constant(k), p.span())?;
                    Ok(ord == std::cmp::Ordering::Equal)
                } else {
                    unknown(p.span(), "MATCH_LITERAL")
                }
            }
            (Pat::Path(p), Val::Tag(id, name)) => {
                let path = self
                    .program
                    .resolve(&f.module, &p.path)
                    .map_err(|s| Signal::Stop("UNKNOWN", s, p.span()))?;
                Ok(path == format!("{id}::{name}"))
            }
            (Pat::Ident(p), Val::Sum(tag, _)) if p.ident == "None" => Ok(*tag == "None"),
            (Pat::TupleStruct(p), Val::Sum(tag, payload)) if p.elems.len() == 1 => {
                let Some(variant) = p.path.get_ident() else {
                    return unknown(p.span(), "MATCH_VARIANT");
                };
                if variant != tag {
                    return Ok(false);
                }
                match &p.elems[0] {
                    Pat::Wild(_) => (),
                    Pat::Tuple(t) if t.elems.is_empty() && matches!(**payload, Val::Unit) => (),
                    Pat::Ident(i) if i.by_ref.is_none() && i.subpat.is_none() => {
                        let path = syn::Path::from(i.ident.clone());
                        if let Ok(id) = self.program.resolve(&f.module, &path) {
                            if let Some((_, k)) = self.program.constants.get(&id) {
                                let Val::Int(n) = &**payload else {
                                    return unknown(p.span(), "CONST_PATTERN");
                                };
                                return Ok(self.compare(n, &Num::constant(*k), p.span())?
                                    == std::cmp::Ordering::Equal);
                            }
                        }
                        self.s.locals.push((i.ident.to_string(), *payload.clone()))
                    }
                    _ => return unknown(p.span(), "MATCH_BINDING"),
                }
                Ok(true)
            }
            _ => unknown(p.span(), "MATCH_PATTERN"),
        }
    }
    pub(super) fn switch(&mut self, f: &Function, e: &syn::ExprMatch) -> Run {
        if e.arms.iter().any(|a| {
            (!self.program.rules.supports_v3() && a.guard.is_some()) || !a.attrs.is_empty()
        }) {
            return unknown(e.span(), "MATCH_GUARD");
        }
        if let Some(id) = self.data_place(&e.expr) {
            return self.variant_match(f, e, id);
        }
        let value = match &*e.expr {
            Expr::Tuple(pair) if self.program.rules.supports_v6() && pair.elems.len() == 2 => {
                self.environment_pair(f, pair)?
            }
            _ => self.eval(f, &e.expr)?,
        };
        if let Some(id) = value.aggregate() {
            if matches!(value, Val::Data(_)) {
                self.s.temps.push(value);
            }
            return self.variant_match(f, e, id);
        }
        if self.program.rules.supports_v6() && matches!(value, Val::Sum(..)) && self.movable(&value)
        {
            return unknown(e.span(), "OWNED_PATTERN");
        }
        if value.id().is_some() {
            return unknown(e.span(), "RESOURCE_PATTERN");
        }
        let plans = if self.program.rules.supports_v3() {
            Some(self.program.match_plan(f, e, &value)?)
        } else {
            None
        };
        for (i, arm) in e.arms.iter().enumerate() {
            let base = self.s.locals.len();
            let matched = if let Some(tests) = &plans {
                self.select(&tests[i], &value, arm.pat.span())?
            } else {
                self.pattern(f, &arm.pat, &value)?
            };
            if matched {
                if let Some((_, guard)) = &arm.guard {
                    let pass = self.condition(f, guard)?;
                    self.s.trace.push(format!(
                        "guard@{} arm {i}={pass}",
                        guard.span().start().line
                    ));
                    if !pass {
                        // Drop the pattern bindings, retain the path constraints.
                        self.cleanup(base, arm.span())?;
                        continue;
                    }
                }
                self.s
                    .trace
                    .push(format!("match@{} arm {i}", e.span().start().line));
                let res = self.eval(f, &arm.body);
                if matches!(
                    res,
                    Ok(_) | Err(Signal::Return(_) | Signal::Break | Signal::Continue)
                ) {
                    self.cleanup(base, arm.span())?;
                }
                return res;
            }
        }
        unknown(e.span(), "MATCH_DOMAIN")
    }
}
