//! Half-open bounds evaluated once. Back edges must preserve the enclosing frame.
//! Never extrapolate from a fixed number of concrete iterations.
use super::*;
use std::cmp::Ordering::{Greater, Less};
use syn::{ExprForLoop, Pat};
impl Machine<'_> {
    fn direct_index(&self, l: &ExprForLoop) -> bool {
        // An untyped literal range is certainly usize only if its unshadowed
        // induction variable indexes a known slice/array directly.
        let Pat::Ident(i) = &*l.pat else { return false };
        for stmt in &l.body.stmts {
            let expr = match stmt {
                syn::Stmt::Local(v) => v.init.as_ref().map(|x| &*x.expr),
                syn::Stmt::Expr(e, _) => Some(e),
                _ => None,
            };
            if let Some(Expr::Index(x)) = expr {
                if let (Expr::Path(p), Expr::Path(n)) = (&*x.expr, &*x.index) {
                    if n.path.is_ident(&i.ident)
                        && p.path
                            .get_ident()
                            .and_then(|k| self.local(&k.to_string()))
                            .is_some_and(|a| matches!(self.s.locals[a].1, Val::Slice(..)))
                    {
                        return true;
                    }
                }
            }
            if matches!(stmt, syn::Stmt::Local(_)) {
                break;
            }
        }
        false
    }
    fn range_parts(&mut self, f: &Function, l: &ExprForLoop) -> Run<(Num, Num, Option<String>)> {
        let at = l.span();
        if let Expr::Range(r) = &*l.expr {
            let (Some(start), Some(end), syn::RangeLimits::HalfOpen(_)) =
                (&r.start, &r.end, &r.limits)
            else {
                return unknown(at, "LOOP_RANGE");
            };
            let Val::Int(lo) = self.eval(f, start)? else {
                return unknown(at, "RANGE_ENDPOINT");
            };
            let Val::Int(hi) = self.eval(f, end)? else {
                return unknown(at, "RANGE_ENDPOINT");
            };
            // Never widen a u8/u16/u32 range to usize. On a 64-bit host
            // equal-width unsigned types have identical arithmetic bounds.
            let word = Some((0, usize::MAX as i128));
            let width = lo.range_width().or(hi.range_width());
            // A discarded induction variable cannot inject the wrong
            // arithmetic width into the loop body. Both bounds are exact.
            let fixed = self.program.rules == Rules::V06
                && matches!(&*l.pat, Pat::Wild(_))
                && lo.exact()
                && hi.exact()
                && (0..=16).contains(&(hi.high - lo.low))
                && width.is_some_and(|(a, b)| a == 0 && lo.low >= 0 && hi.high <= b);
            if width.is_some() && width != word && !fixed {
                return unknown(at, "RANGE_WIDTH");
            }
            if width.is_none() && !matches!(&*l.pat, Pat::Wild(_)) && !self.direct_index(l) {
                return unknown(at, "RANGE_INFERENCE");
            }
            if lo.low < 0 || hi.low < 0 || hi.high > usize::MAX as i128 {
                return unknown(at, "RANGE_WIDTH");
            }
            return Ok((lo, hi, None));
        }
        let seq = match &*l.expr {
            Expr::MethodCall(m)
                if m.method == "iter" && m.args.is_empty() && m.turbofish.is_none() =>
            {
                self.eval(f, &m.receiver)?
            }
            Expr::Path(_) => self.eval(f, &l.expr)?,
            _ => return unknown(at, "ITERATOR"),
        };
        let Val::Slice(k, Kind::Bytes | Kind::Array) = seq else {
            return unknown(at, "ITERATOR");
        };
        Ok((Num::constant(0), Num::len(&k), Some(k)))
    }
    // For a fixed, nonempty range with no observable counter, check the
    // first transition on the real state, then an arbitrary transition
    // with every carried float at top. Require exact preservation of all
    // other enclosing places and obligations. A break/return keeps its
    // own exit state. No approximate transition can certify a violation.
    fn float_steps(&mut self, f: &Function, l: &ExprForLoop) -> Run {
        let floor = self.s.owner_floor;
        let forget = |slots: &mut [(String, Val)]| {
            for (_, value) in &mut slots[floor..] {
                if let Val::Float(v) = value {
                    v.widen();
                }
            }
        };
        for arbitrary in [false, true] {
            if arbitrary {
                self.s.approximate = true;
                self.s.trace.push("loop: arbitrary float state".into());
                forget(&mut self.s.locals);
            }
            let effects = self.s.before_iteration();
            let mut before = self.s.locals.clone();
            match self.block(f, &l.body) {
                Ok(Val::Unit) | Err(Signal::Continue) => (),
                Err(Signal::Break) => return Ok(Val::Unit),
                Err(e) => return Err(e),
                _ => return unknown(l.span(), "LOOP_RESULT"),
            }
            let mut after = self.s.locals.clone();
            forget(&mut before);
            forget(&mut after);
            // Type inference may resolve an initially untyped literal in a
            // later assignment. A changing type cannot be used as a fixed point.
            if before != after || !self.s.preserves(&effects) {
                return unknown(l.span(), "LOOP_CARRIED_STATE");
            }
        }
        Ok(Val::Unit)
    }

    fn step(&mut self, f: &Function, l: &ExprForLoop, index: &Num, key: Option<&str>) -> Run<bool> {
        let first = self.s.locals.len();
        let effects = self.s.before_iteration();
        let before = self.s.locals.clone();
        let value = match key {
            None => index.clone(),
            Some(k) => {
                let x = Num::byte(k, index, &self.s);
                if index.exact() {
                    x
                } else {
                    Num::named("u8", &self.s.domain.fresh("byte")).unwrap()
                }
            }
        };
        let pat = match &*l.pat {
            Pat::Reference(r) if key.is_some() && r.mutability.is_none() => &*r.pat,
            p => p,
        };
        match pat {
            Pat::Ident(p) if p.by_ref.is_none() && p.subpat.is_none() => {
                self.s.locals.push((p.ident.to_string(), Val::Int(value)))
            }
            Pat::Wild(_) => (),
            _ => return unknown(l.pat.span(), "LOOP_PATTERN"),
        }
        let res = self.block(f, &l.body);
        let stop = match res {
            Ok(Val::Unit) | Err(Signal::Continue) => false,
            Err(Signal::Break) => true,
            Err(Signal::Return(v)) => {
                self.cleanup(first, l.span())?;
                return Err(Signal::Return(v));
            }
            Err(s) => return Err(s),
            _ => return unknown(l.span(), "LOOP_RESULT"),
        };
        self.cleanup(first, l.span())?;
        if !stop && (before != self.s.locals || !self.s.preserves(&effects)) {
            return unknown(l.span(), "LOOP_CARRIED_STATE");
        }
        self.s.domain.forget_operations();
        Ok(stop)
    }
    pub(super) fn range_loop(&mut self, f: &Function, l: &ExprForLoop) -> Run {
        let at = l.span();
        if self.program.rules == Rules::V06 && !matches!(&*l.expr, Expr::Range(_)) {
            return self.cursor_loop(f, l);
        }
        let (lo, hi, key) = self.range_parts(f, l)?;
        let lo = lo.narrowed(&self.s);
        let hi = hi.narrowed(&self.s);
        let slice = key.as_deref();
        if self.program.rules == Rules::V06
            && slice.is_none()
            && lo.exact()
            && hi.exact()
            && (2..=16).contains(&(hi.high - lo.low))
            && matches!(&*l.pat, Pat::Wild(_))
            && self.s.locals[self.s.owner_floor..]
                .iter()
                .any(|(_, v)| matches!(v, Val::Float(_)))
        {
            return self.float_steps(f, l);
        }
        if lo.exact() && hi.exact() && hi.high - lo.low <= 16 {
            for i in lo.low..hi.high {
                if self.step(f, l, &Num::constant(i).typed("usize"), slice)? {
                    break;
                }
            }
            return Ok(Val::Unit);
        }
        if self.compare(&lo, &hi, at)? != Less {
            return Ok(Val::Unit);
        }
        let first = lo.clone().typed("usize");
        if self.step(f, l, &first, slice)? {
            return Ok(Val::Unit);
        }
        let Val::Int(next) = self.integer(&first, &Num::constant(1), &syn::parse_quote!(+), at)?
        else {
            return unknown(at, "RANGE_STEP");
        };
        if self.compare(&next, &hi, at)? != Less {
            return Ok(Val::Unit);
        }
        // Every subsequent index is strictly above the lower bound and below the
        // evaluated upper bound. There is no carried mutable state on a back edge.
        let idx = Num::named("usize", &self.s.domain.fresh("induction")).unwrap();
        let (i, a) = self.points(&idx, &lo, at)?;
        let (_, b) = self.points(&idx, &hi, at)?;
        self.s
            .domain
            .assume(i, a, Greater)
            .and_then(|_| self.s.domain.assume(i, b, Less))
            .map_err(|_| Signal::Stop("UNKNOWN", "LOOP_INVARIANT", at))?;
        self.s.trace.push("induction: start < i < end".into());
        match self.step(f, l, &idx, slice) {
            Err(Signal::Stop(_, _, _)) => unknown(at, "LOOP_WITNESS_NEEDED"),
            Err(s) => Err(s),
            Ok(_) => Ok(Val::Unit),
        }
    }
}

// No extrapolation past the last executed back edge.
impl Machine<'_> {
    pub(super) fn bounded_loop(
        &mut self,
        f: &Function,
        body: &syn::Block,
        cond: Option<&Expr>,
    ) -> Run {
        for _ in 0..=16 {
            if let Some(test) = cond {
                if !self.condition(f, test)? {
                    return Ok(Val::Unit);
                }
            }
            match self.block(f, body) {
                Ok(Val::Unit) | Err(Signal::Continue) => (),
                Err(Signal::Break) => return Ok(Val::Unit),
                Err(e) => return Err(e),
                _ => return unknown(body.span(), "LOOP_RESULT"),
            }
        }
        unknown(body.span(), "LOOP_CARRIED_STATE")
    }
}
