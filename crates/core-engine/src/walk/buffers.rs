//! Fixed scalar views preserve closed cells under v1. Legacy byte
//! views carry lengths only. Overloaded operations are not summarized.
use super::*;
use syn::{ExprIndex, ExprMethodCall, RangeLimits};

fn width(ty: &str) -> Option<usize> {
    Some(match ty {
        "u8" => 1,
        "u16" => 2,
        "u32" => 4,
        "u64" => 8,
        _ => return None,
    })
}

impl Machine<'_> {
    pub(super) fn fresh_integer(&mut self, ty: &str) -> Val {
        Val::Int(Num::named(ty, &self.s.domain.fresh("read")).unwrap())
    }
    pub(super) fn fixed(&mut self, f: &Function, e: &Expr) -> Run<usize> {
        if let Val::Int(n) = self.eval(f, e)? {
            let n = n.narrowed(&self.s);
            if n.exact() && n.low >= 0 && n.high <= isize::MAX as i128 {
                return Ok(n.low as usize);
            }
        }
        unknown(e.span(), "DYNAMIC_RANGE")
    }
    pub(super) fn borrow_view(&mut self, f: &Function, e: &Expr) -> Run {
        let expr = e;
        {
            if let Expr::Index(i) = e {
                if let Some(v) = self.sequence_place(&i.expr) {
                    if let Some(slice) = self.nested_slice(f, &v, i)? {
                        return Ok(slice);
                    }
                }
            }
            if let Some(v) = self.sequence_place(expr) {
                return Ok(v);
            }
            if let Some(id) = self.box_place(expr) {
                return Ok(Val::BoxLoan(id));
            }
        }
        if let Some(id) = self.data_place(e) {
            return Ok(Val::Loan(id));
        }
        match self.eval(f, e)? {
            Val::Data(i) => {
                self.s.temps.push(Val::Data(i));
                Ok(Val::Loan(i))
            }
            Val::Fixed(items)
                if self.program.rules == Rules::V10 && items.iter().all(Val::scalar_copy) =>
            {
                Ok(Val::Fixed(items))
            }
            bytes @ (Val::Bytes(_)
            | Val::Text(_)
            | Val::Slice(..)
            | Val::StrArg(_)
            | Val::View(..)
            | Val::Window(..)
            | Val::Item(..)) => Ok(bytes),
            _ => unknown(e.span(), "UNSUPPORTED_REFERENCE"),
        }
    }
    // Only materialize exact immutable scalar coordinates. Keep the
    // original element identity for later comparisons and arithmetic.
    pub(super) fn slice_cells(
        &self,
        key: &str,
        kind: &Kind,
        first: usize,
        len: usize,
        at: Span,
    ) -> Run<Vec<Val>> {
        if len > 256
            || !matches!(kind, Kind::Array | Kind::Bytes | Kind::Integer(_))
            || Num::named(kind.ty(), "").is_none()
        {
            return unknown(at, "SLICE_RECEIVER");
        }
        Ok((first..first + len)
            .map(|i| {
                Val::Int(Num::element(
                    kind.ty(),
                    key,
                    &Num::constant(i as i128),
                    &self.s,
                ))
            })
            .collect())
    }
    pub(super) fn subview(&mut self, f: &Function, i: &ExprIndex) -> Run {
        let Expr::Range(r) = &*i.index else {
            return unknown(i.span(), "INDEX_TYPE");
        };
        if !matches!(r.limits, RangeLimits::HalfOpen(_)) {
            return unknown(i.span(), "RANGE_KIND");
        }
        let seq = self.eval(f, &i.expr)?;
        if self.program.rules == Rules::V10 {
            match &seq {
                Val::Fixed(items) => {
                    let limits = self.endpoints(f, r, Num::constant(items.len() as i128))?;
                    let (first, len) =
                        self.checked_range(limits, items.len(), i.span(), "OUT_OF_BOUNDS")?;
                    if !items.iter().all(Val::scalar_copy)
                        || self
                            .slot(&i.expr)
                            .is_some_and(|k| self.s.locals[k].1 != seq)
                    {
                        return unknown(i.span(), "SLICE_RECEIVER");
                    }
                    return Ok(Val::Fixed(items[first..first + len].to_vec()));
                }
                Val::Slice(key, kind) if !matches!(kind, Kind::Window(_)) => {
                    let len = Num::len(key);
                    if r.start.is_none() && r.end.is_none() {
                        return Ok(seq);
                    }
                    let (a, b) = self.endpoints(f, r, len.clone())?;
                    if self.compare(&a, &b, i.span())?.is_gt()
                        || self.compare(&b, &len, i.span())?.is_gt()
                    {
                        return self.panic_risk(i.span(), "OUT_OF_BOUNDS");
                    }
                    let (a, b) = (a.narrowed(&self.s), b.narrowed(&self.s));
                    if !a.exact() || !b.exact() {
                        return unknown(i.span(), "DYNAMIC_RANGE");
                    }
                    let cells = self.slice_cells(
                        key,
                        kind,
                        a.low as usize,
                        (b.low - a.low) as usize,
                        i.span(),
                    )?;
                    return Ok(Val::Fixed(cells));
                }
                _ => (),
            }
        }
        if seq.sequence_id().is_some() {
            return self.sequence_index(f, &seq, i);
        }
        let seq = if matches!(seq, Val::StrArg(_)) {
            Val::Text(None)
        } else {
            seq
        };
        let len = match &seq {
            Val::Text(Some(t)) => Some(t.len()),
            Val::Text(None) => None,
            Val::Bytes(n) => Some(*n),
            Val::Slice(key, Kind::Array | Kind::Bytes) => {
                let n = Num::len(key).narrowed(&self.s);
                n.exact().then_some(n.low as usize)
            }
            _ => return unknown(i.span(), "SLICE_RECEIVER"),
        };
        // Evaluate both endpoints in Rust order, even if the left endpoint
        // is symbolic. Computing the end can itself overflow before indexing.
        let start = match &r.start {
            Some(e) => match self.eval(f, e)? {
                Val::Int(n) => n.narrowed(&self.s),
                _ => return unknown(e.span(), "INDEX_TYPE"),
            },
            None => Num::constant(0),
        };
        let left = if start.exact() && start.low >= 0 {
            usize::try_from(start.low).ok()
        } else {
            None
        };
        let right = match &r.end {
            Some(e) => self.fixed(f, e)?,
            None => match len {
                Some(n) => n,
                None if left == Some(0) => return Ok(seq),
                None => return unknown(i.span(), "DYNAMIC_RANGE"),
            },
        };
        let Some(left) = left else {
            return unknown(i.span(), "DYNAMIC_RANGE");
        };
        if left > right || len.is_some_and(|n| right > n) {
            return self.panic_risk(i.span(), "OUT_OF_BOUNDS");
        }
        if len.is_none() && right > 0 {
            return unknown(i.span(), "UNPROVEN_SLICE_BOUNDS");
        }
        if let Val::Text(s) = seq {
            if let Some(t) = s {
                if !t.is_char_boundary(left) || !t.is_char_boundary(right) {
                    return self.panic_risk(i.span(), "UTF8_BOUNDARY");
                }
                return Ok(Val::Text(Some(t[left..right].into())));
            }
            return Ok(Val::Text(Some(String::new())));
        }
        Ok(Val::Bytes(right - left))
    }
    pub(super) fn index_bound(&self, n: &Num, len: usize, at: Span) -> Run<()> {
        let n = n.narrowed(&self.s);
        if n.high < len as i128 && n.low >= 0 {
            Ok(())
        } else if n.low >= len as i128 {
            self.panic_risk(at, "OUT_OF_BOUNDS")
        } else {
            unknown(at, "UNPROVEN_SLICE_BOUNDS")
        }
    }
    pub(super) fn store_byte(&mut self, f: &Function, i: &ExprIndex, rhs: Val) -> Run {
        if self.program.rules == Rules::V10 {
            if let Some(slot) = self.slot(&i.expr) {
                if let Val::Fixed(cells) = &self.s.locals[slot].1 {
                    if !rhs.scalar_copy() || !cells.iter().all(Val::scalar_copy) {
                        return unknown(i.span(), "ARRAY_WRITE");
                    }
                    let len = cells.len();
                    // Assignment evaluates the RHS first. Evaluate the index
                    // once, then update the live local, never a saved clone.
                    let index = self.index_number(f, &i.index)?;
                    return self.store_fixed(slot, len, &index, rhs, i.span());
                }
            }
        }

        if !matches!(&*i.expr, Expr::Path(_)) || !matches!(rhs, Val::Int(_)) {
            return unknown(i.span(), "ARRAY_WRITE");
        }
        if let Val::Bytes(n) = self.eval(f, &i.expr)? {
            if let Val::Int(idx) = self.eval(f, &i.index)? {
                self.index_bound(&idx, n, i.span())?;
                return Ok(Val::Unit);
            }
        }
        unknown(i.span(), "ARRAY_WRITE")
    }
    pub(super) fn endian_call(
        &mut self,
        path: &syn::Path,
        args: &[Val],
        at: Span,
    ) -> Run<Option<Val>> {
        if path.leading_colon.is_some()
            || path.segments.len() != 2
            || path.segments.iter().any(|p| !p.arguments.is_empty())
        {
            return Ok(None);
        }
        let ty = path.segments[0].ident.to_string();
        if let Some(n) = width(&ty) {
            if matches!(
                path.segments[1].ident.to_string().as_str(),
                "from_le_bytes" | "from_be_bytes"
            ) {
                if !matches!(args,[Val::Bytes(len)] if *len==n) {
                    return unknown(at, "BYTE_WIDTH");
                }
                return Ok(Some(self.fresh_integer(&ty)));
            }
        }
        Ok(None)
    }
    pub(super) fn buffer_method(
        &mut self,
        f: &Function,
        m: &ExprMethodCall,
        receiver: &Val,
    ) -> Run<Option<Val>> {
        let v = match (receiver, m.method.to_string().as_str(), m.args.len()) {
            (Val::Int(n), "to_be_bytes" | "to_le_bytes", 0) => {
                let Some((0, hi)) = n.range_width() else {
                    return unknown(m.span(), "BYTE_WIDTH");
                };
                Val::Bytes((128 - hi.leading_zeros()) as usize / 8)
            }
            (Val::Bytes(dst), "copy_from_slice", 1) => {
                if !matches!(&*m.receiver, Expr::Path(_) | Expr::Index(_)) {
                    return unknown(m.span(), "COPY_PLACE");
                }
                let Val::Bytes(src) = self.eval(f, &m.args[0])? else {
                    return unknown(m.span(), "COPY_LENGTH");
                };
                if *dst != src {
                    return self.panic_risk(m.span(), "COPY_LENGTH");
                }
                Val::Unit
            }
            (Val::Bytes(n), "len", 0) => Val::Int(Num::constant(*n as i128).typed("usize")),
            (Val::Bytes(n), "is_empty", 0) => Val::Bool(*n == 0),
            _ => return Ok(None),
        };
        Ok(Some(v))
    }
}
