use super::*;
use syn::{Pat, Stmt};

impl Machine<'_> {
    pub(super) fn block(&mut self, f: &Function, b: &syn::Block) -> Run {
        if let Some(item) = b.stmts.iter().find(|s| matches!(s, Stmt::Item(_))) {
            return unknown(item.span(), "BLOCK_ITEM");
        }
        let base = self.s.locals.len();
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
            match s {
                Stmt::Local(l) if l.attrs.is_empty() => {
                    let Some(init) = &l.init else {
                        return unknown(l.span(), "UNINITIALIZED");
                    };
                    let pat = if let Pat::Type(t) = &l.pat {
                        &*t.pat
                    } else {
                        &l.pat
                    };
                    let v = self.eval_value(f, &init.expr, !matches!(pat, Pat::Wild(_)))?;
                    if let Some((_, alt)) = &init.diverge {
                        if !matches!(v, Val::Sum(..)) {
                            return unknown(l.span(), "LET_ELSE");
                        }
                        if !self.pattern(f, &l.pat, &v)? {
                            self.eval(f, alt)?;
                            return unknown(alt.span(), "DIVERGENCE");
                        }
                        continue;
                    }
                    if matches!(v, Val::Ref(_) | Val::Record(_)) {
                        return unknown(l.span(), "STORED_ALIAS");
                    }
                    let (p, v) = if let Pat::Type(t) = &l.pat {
                        let v = if let (Val::Int(num), Type::Path(ty)) = (&v, t.ty.as_ref()) {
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
                        Pat::Wild(_) => self.dispose(v, l.span())?,
                        _ => return unknown(l.span(), "PATTERN"),
                    }
                }
                Stmt::Expr(e, semi) => {
                    let tail = semi.is_none() && n + 1 == b.stmts.len();
                    let value = self.eval_value(f, e, tail)?;
                    if tail {
                        return Ok(value);
                    }
                    self.dispose(value, e.span())?;
                }
                Stmt::Macro(m)
                    if (m.mac.path.is_ident("panic") && m.mac.tokens.is_empty())
                        || self.window_panic(&m.mac) =>
                {
                    return self.panic_risk(m.span(), "EXPLICIT_PANIC")
                }
                _ => return unknown(s.span(), "UNSUPPORTED_STATEMENT"),
            }
        }
        Ok(Val::Unit)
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
            self.boolean(f, &e.cond)?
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
        if self.program.rules == Rules::V03 {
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
        if e.arms
            .iter()
            .any(|a| (self.program.rules != Rules::V03 && a.guard.is_some()) || !a.attrs.is_empty())
        {
            return unknown(e.span(), "MATCH_GUARD");
        }
        let value = self.eval(f, &e.expr)?;
        if value.id().is_some() {
            return unknown(e.span(), "RESOURCE_PATTERN");
        }
        let plans = if self.program.rules == Rules::V03 {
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
                    let pass = self.boolean(f, guard)?;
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
