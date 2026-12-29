//! Operations on closed, bounded Copy places. A slice is a range in the
//! original place, not another owner. No view escapes the operation.
use super::*;
use std::cmp::Ordering::{Equal, Greater};
use syn::{ExprMethodCall, Pat};

impl Val {
    pub(super) fn scalar_copy(&self) -> bool {
        matches!(
            self,
            Val::Int(_) | Val::Bool(_) | Val::Wide(_) | Val::Char(..) | Val::Float(_)
        )
    }
}

enum Store {
    Local(usize),
    Sequence(usize, usize),
    Temporary(Vec<Val>),
}
struct Region {
    store: Store,
    first: usize,
    len: usize,
}

impl Machine<'_> {
    pub(super) fn tuple_base(&self, e: &Expr) -> bool {
        matches!(e, Expr::Tuple(_) | Expr::Call(_) | Expr::MethodCall(_))
            || self
                .slot(e)
                .is_some_and(|i| matches!(self.s.locals[i].1, Val::Tuple(_)))
    }

    pub(super) fn destructure(&mut self, p: &Pat, v: Val) -> Run<()> {
        let at = p.span();
        let (pats, cells) = match (p, v) {
            (Pat::Tuple(t), Val::Tuple(c)) => (&t.elems, c),
            (Pat::Slice(s), Val::Fixed(c)) => (&s.elems, c),
            _ => return unknown(at, "CLOSED_PATTERN"),
        };
        if pats.len() != cells.len() || !cells.iter().all(Val::scalar_copy) {
            return unknown(at, "CLOSED_PATTERN");
        }
        for (pat, cell) in pats.iter().zip(cells) {
            match pat {
                Pat::Wild(w) if w.attrs.is_empty() => (),
                Pat::Ident(n) if n.attrs.is_empty() && n.by_ref.is_none() && n.subpat.is_none() => {
                    self.s.locals.push((n.ident.to_string(), cell));
                }
                _ => return unknown(pat.span(), "CLOSED_PATTERN"),
            }
        }
        Ok(())
    }

    pub(super) fn scalar_equal(&mut self, a: &Val, b: &Val, at: Span) -> Run<bool> {
        match (a, b) {
            (Val::Int(x), Val::Int(y)) if x.fits(y.range_width()) && y.fits(x.range_width()) => {
                Ok(self.compare(x, y, at)? == Equal)
            }
            (Val::Wide(_), _) | (_, Val::Wide(_)) => Ok(self.wide_compare(a, b, at)? == Equal),
            (Val::Bool(x), Val::Bool(y)) => Ok(x == y),
            (Val::Char(Some(x), _), Val::Char(Some(y), _)) => Ok(x == y),
            _ => unknown(at, "ELEMENT_COMPARISON"),
        }
    }
    pub(super) fn closed_base(&self, e: &Expr) -> bool {
        match e {
            Expr::Reference(r)=>self.closed_base(&r.expr),
            Expr::Paren(p)=>self.closed_base(&p.expr),
            Expr::Index(i) if matches!(&*i.index,Expr::Range(_))=>self.closed_base(&i.expr),
            Expr::Array(_)|Expr::Repeat(_)=>true,
            _=>self.slot(e).is_some_and(|i| matches!(self.s.locals[i].1,Val::Fixed(_))) ||
                self.sequence_place(e).is_some_and(|v|matches!(v,Val::Sequence(i,_) if self.s.sequences[i].closed_len().is_some())),
        }
    }
    // Partition by the actual index, including the one-past endpoint.
    fn endpoint(&mut self, n: &Num, len: usize, at: Span) -> Run<usize> {
        let x = n.narrowed(&self.s);
        if x.low < 0 || !x.fits(None) {
            return unknown(at, "INDEX_TYPE");
        }
        if self.compare(&x, &Num::constant(len as i128), at)? == Greater {
            self.s.trace.push(format!("index > {len}"));
            return self.panic_risk(at, "OUT_OF_BOUNDS");
        }
        let x = x.narrowed(&self.s);
        if x.exact() {
            return Ok(x.low as usize);
        }
        for i in x.low as usize..=len {
            if self.compare(&x, &Num::constant(i as i128), at)? == Equal {
                return Ok(i);
            }
        }
        unknown(at, "UNRESOLVED_BOUND")
    }
    pub(super) fn endpoints(
        &mut self,
        f: &Function,
        range: &syn::ExprRange,
        n: Num,
    ) -> Run<(Num, Num)> {
        if !matches!(range.limits, syn::RangeLimits::HalfOpen(_)) {
            return unknown(range.span(), "RANGE_KIND");
        }
        let first = if let Some(x) = &range.start {
            self.index_number(f, x)?
        } else {
            Num::constant(0)
        };
        let end = if let Some(x) = &range.end {
            self.index_number(f, x)?
        } else {
            n
        };
        Ok((first, end))
    }
    pub(super) fn checked_range(
        &mut self,
        limits: (Num, Num),
        n: usize,
        at: Span,
        reversed: &'static str,
    ) -> Run<(usize, usize)> {
        let a = self.endpoint(&limits.0, n, at)?;
        let b = self.endpoint(&limits.1, n, at)?;
        if a > b {
            self.s.trace.push(format!("reversed {a}..{b}"));
            return self.panic_risk(at, reversed);
        }
        Ok((a, b - a))
    }
    fn region(&mut self, f: &Function, e: &Expr) -> Run<Region> {
        match e {
            Expr::Reference(r) if r.mutability.is_none() => return self.region(f, &r.expr),
            Expr::Paren(p) => return self.region(f, &p.expr),
            Expr::Index(i) => {
                let Expr::Range(range) = &*i.index else {
                    return unknown(i.span(), "SLICE_RANGE");
                };
                let mut base = self.region(f, &i.expr)?;
                let limits = self.endpoints(f, range, Num::constant(base.len as i128))?;
                let (a, len) = self.checked_range(limits, base.len, i.span(), "OUT_OF_BOUNDS")?;
                base.first += a;
                base.len = len;
                return Ok(base);
            }
            _ => (),
        }
        if let Some(v @ Val::Sequence(..)) = self.sequence_place(e) {
            let id = self.current(&v, e.span())?;
            let seq = &self.s.sequences[id];
            if let Some(len) = seq.closed_len() {
                return Ok(Region {
                    store: Store::Sequence(id, seq.revision),
                    first: 0,
                    len,
                });
            }
            return unknown(e.span(), "OPEN_SEQUENCE");
        }
        if let Some(slot) = self.slot(e) {
            if let Val::Fixed(v) = &self.s.locals[slot].1 {
                if !v.iter().all(Val::scalar_copy) {
                    return unknown(e.span(), "ARRAY_ELEMENT");
                }
                return Ok(Region {
                    store: Store::Local(slot),
                    first: 0,
                    len: v.len(),
                });
            }
        }
        if let Val::Fixed(v) = self.eval(f, e)? {
            return Ok(Region {
                len: v.len(),
                store: Store::Temporary(v),
                first: 0,
            });
        }
        unknown(e.span(), "UNBOUND_ARRAY")
    }
    fn read_region(&mut self, r: &Region, at: Span) -> Run<Vec<Val>> {
        let range = r.first..r.first + r.len;
        let items = match &r.store {
            Store::Local(i) => {
                let Val::Fixed(c) = &self.s.locals[*i].1 else {
                    return unknown(at, "ARRAY_STATE");
                };
                c.get(range).map(<[Val]>::to_vec)
            }
            Store::Temporary(c) => c.get(range).map(<[Val]>::to_vec),
            Store::Sequence(id, revision) if self.s.sequences[*id].revision == *revision => {
                let mut cells = Vec::new();
                for i in range {
                    cells.push(self.element_read(*id, &Num::constant(i as i128), at)?);
                }
                Some(cells)
            }
            _ => None,
        };
        items
            .filter(|xs| xs.iter().all(Val::scalar_copy))
            .ok_or(Signal::Stop("UNKNOWN", "ARRAY_STATE", at))
    }
    fn write_region(&mut self, r: Region, items: Vec<Val>, at: Span) -> Run {
        if items.len() != r.len {
            self.s
                .trace
                .push(format!("copy length {} != {}", items.len(), r.len));
            return self.panic_risk(at, "LENGTH_MISMATCH");
        }
        match r.store {
            Store::Local(i) => {
                let Val::Fixed(c) = &mut self.s.locals[i].1 else {
                    return unknown(at, "ARRAY_STATE");
                };
                let Some(dest) = c.get_mut(r.first..r.first + r.len) else {
                    return unknown(at, "ARRAY_STATE");
                };
                for (to, mut val) in dest.iter_mut().zip(items) {
                    if !to.scalar_copy() {
                        return unknown(at, "ARRAY_ELEMENT");
                    }
                    if let (Val::Int(old), Val::Int(new)) = (&*to, &mut val) {
                        if old.range_width().is_some() {
                            *new = new.clone().with_width_of(old, at)?;
                        }
                    }
                    *to = val;
                }
            }
            Store::Sequence(i, rev) if self.s.sequences[i].revision == rev => {
                self.commit_copy(i, &Num::constant(r.first as i128), items, at)?
            }
            _ => return unknown(at, "ARRAY_STATE"),
        }
        Ok(Val::Unit)
    }
    pub(super) fn closed_call(&mut self, f: &Function, m: &ExprMethodCall) -> Run {
        let at = m.span();
        let mut dst = self.region(f, &m.receiver)?;
        match (m.method.to_string().as_str(), m.args.len()) {
            ("contains", 1) => {
                let Expr::Reference(r) = &m.args[0] else {
                    return unknown(at, "ELEMENT_REFERENCE");
                };
                if r.mutability.is_some() {
                    return unknown(at, "ELEMENT_REFERENCE");
                }
                let needle = self.eval(f, &r.expr)?;
                if !needle.scalar_copy() {
                    return unknown(at, "ELEMENT_COMPARISON");
                }
                for item in self.read_region(&dst, at)? {
                    if self.scalar_equal(&item, &needle, at)? {
                        return Ok(Val::Bool(true));
                    }
                }
                Ok(Val::Bool(false))
            }
            ("copy_from_slice", 1) => {
                let arg = &m.args[0];
                let snapshot = if self.closed_base(arg) {
                    let src = self.region(f, arg)?;
                    self.read_region(&src, at)?
                } else {
                    // Evaluate open inputs before testing their length. An
                    // endpoint can itself panic, even when the start is symbolic.
                    match self.eval(f, arg)? {
                        Val::Fixed(items) if items.iter().all(Val::scalar_copy) => items,
                        Val::Slice(key, kind) => {
                            let len = Num::len(&key);
                            if self.compare(&len, &Num::constant(dst.len as i128), at)? != Equal {
                                return self.panic_risk(at, "LENGTH_MISMATCH");
                            }
                            self.slice_cells(&key, &kind, 0, dst.len, at)?
                        }
                        _ => return unknown(at, "SLICE_RECEIVER"),
                    }
                };
                self.write_region(dst, snapshot, at)
            }
            ("copy_within", 2) => {
                let Expr::Range(range) = &m.args[0] else {
                    return unknown(at, "SLICE_RANGE");
                };
                let limits = self.endpoints(f, range, Num::constant(dst.len as i128))?;
                let index = self.index_number(f, &m.args[1])?;
                let (a, len) = self.checked_range(limits, dst.len, at, "REVERSED_RANGE")?;
                let dest = self.endpoint(&index, dst.len, at)?;
                if len > dst.len - dest {
                    self.s
                        .trace
                        .push(format!("copy {len} > {} - {dest}", dst.len));
                    return self.panic_risk(at, "OUT_OF_BOUNDS");
                }
                dst.len = len;
                let origin = dst.first;
                dst.first = origin + a;
                let snapshot = self.read_region(&dst, at)?;
                dst.first = origin + dest;
                self.write_region(dst, snapshot, at)
            }
            _ => unknown(at, "CLOSED_CALL"),
        }
    }
}
