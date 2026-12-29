use super::*;
use syn::{BinOp, ExprIndex};

impl Machine<'_> {
    pub(in crate::walk) fn index_number(&mut self, f: &Function, e: &Expr) -> Run<Num> {
        match self.eval(f, e)? {
            Val::Int(n) if n.low >= 0 => Ok(n.typed("usize")),
            _ => unknown(e.span(), "INDEX_TYPE"),
        }
    }
    pub(in crate::walk) fn element_value(&self, id: usize, value: &Val, at: Span) -> Run {
        match (self.s.sequences[id].element(), value) {
            (Some(Field::Scalar(t)), Val::Int(n)) if Num::named(t, "").is_some() => {
                Ok(Val::Int(n.typed(t)))
            }
            (Some(Field::Scalar(t)), Val::Bool(_)) if t == "bool" => Ok(value.clone()),
            (Some(Field::Scalar(t)), Val::Char(..)) if t == "char" => Ok(value.clone()),
            _ => unknown(at, "ELEMENT_VALUE"),
        }
    }
    pub(in crate::walk) fn element_read(&mut self, id: usize, index: &Num, at: Span) -> Run {
        let s = &self.s.sequences[id];
        let Some(Field::Scalar(ty)) = s.element() else {
            return unknown(at, "ELEMENT_VALUE");
        };
        let ty = ty.clone();
        for (idx, v) in s.writes.clone().into_iter().rev() {
            let (x, y) = self.points(index, &idx, at)?;
            let (lo, hi) = self.s.domain.range(x, y);
            if lo == 0 && hi == 0 {
                return Ok(v);
            }
            if lo <= 0 && hi >= 0 {
                // Split on actual identity. Neither the old value nor the
                // overwritten one is valid for both branches.
                if self.compare(index, &idx, at)? == Equal {
                    return Ok(v);
                }
            }
        }
        let key = format!("@seq{id}:{}", self.s.sequences[id].revision);
        if ty == "bool" {
            let b = Val::Bool(self.flag(&key)?);
            self.s.sequences[id].writes.push((index.clone(), b.clone()));
            return Ok(b);
        }
        if ty == "char" {
            let v = Val::Char(None, self.choose(4)? + 1);
            self.s.sequences[id].writes.push((index.clone(), v.clone()));
            return Ok(v);
        }
        if Num::named(&ty, "").is_none() {
            return unknown(at, "ELEMENT_VALUE");
        }
        let v = Val::Int(Num::element(&ty, &key, index, &self.s));
        if !index.narrowed(&self.s).exact() {
            // A fresh coordinate is valid for the first unconstrained read.
            // Cache it so the same subscript cannot be assigned another value.
            let value = self.fresh_integer(&ty);
            self.s.sequences[id]
                .writes
                .push((index.clone(), value.clone()));
            return Ok(value);
        }
        self.s.sequences[id].writes.push((index.clone(), v.clone()));
        Ok(v)
    }

    pub(in crate::walk) fn item_read(&mut self, v: &Val, at: Span) -> Run {
        let Val::Item(_, _, n) = v else {
            return unknown(at, "DEREFERENCE");
        };
        let id = self.current(v, at)?;
        self.element_read(id, n, at)
    }

    fn checked_index(&mut self, f: &Function, v: &Val, i: &ExprIndex) -> Run<(usize, Num)> {
        if matches!(v, Val::Item(..)) {
            return unknown(i.span(), "NESTED_ELEMENT");
        }
        let n = self.index_number(f, &i.index)?;
        let id = self.current(v, i.span())?;
        let len = if let Val::Window(_, _, range) = v {
            range.1.clone()
        } else {
            self.s.sequences[id].len.clone()
        };
        if self.compare(&n, &len, i.span())? != Less {
            return self.panic_risk(i.span(), "OUT_OF_BOUNDS");
        }
        if let Val::Window(_, _, range) = v {
            let off = &range.0;
            let Val::Int(index) = self.integer(off, &n, &syn::parse_quote!(+), i.span())? else {
                return unknown(i.span(), "INDEX_TYPE");
            };
            return Ok((id, index));
        }
        Ok((id, n))
    }

    pub(in crate::walk) fn index_loan(&mut self, f: &Function, v: &Val, i: &ExprIndex) -> Run {
        if let Expr::Range(r) = &*i.index {
            return self.range_view(f, v, r, false, i.span());
        }
        let (id, n) = self.checked_index(f, v, i)?;
        Ok(Val::Item(id, self.s.sequences[id].revision, n))
    }

    pub(in crate::walk) fn sequence_index(&mut self, f: &Function, v: &Val, i: &ExprIndex) -> Run {
        if let Expr::Range(r) = &*i.index {
            return self.range_view(f, v, r, false, i.span());
        }
        let (id, n) = self.checked_index(f, v, i)?;
        let value = self.element_read(id, &n, i.span())?;
        self.guarded_slot(i, id);
        Ok(value)
    }

    pub(super) fn char_boundary(&mut self, id: usize, n: &Num, at: Span) -> Run<bool> {
        let s = &self.s.sequences[id];
        let k = n.narrowed(&self.s);
        if k.exact() {
            if k.low == 0 {
                return Ok(true);
            }
            if let Some(t) = &s.text {
                return Ok(t.is_char_boundary(k.low as usize));
            }
        }
        let (x, y) = self.points(n, &s.len.clone(), at)?;
        match self.s.domain.range(x, y) {
            (0, 0) => Ok(true),
            (lo, _) if lo > 0 => Ok(false),
            _ => unknown(at, "UTF8_BOUNDARY"),
        }
    }

    pub(super) fn range_view(
        &mut self,
        f: &Function,
        v: &Val,
        r: &syn::ExprRange,
        get: bool,
        at: Span,
    ) -> Run {
        if matches!(v, Val::Item(..) | Val::Window(..)) {
            return unknown(at, "NESTED_RANGE");
        }
        if !matches!(r.limits, syn::RangeLimits::HalfOpen(_)) {
            return unknown(at, "RANGE_KIND");
        }
        let left = match &r.start {
            Some(e) => self.index_number(f, e)?,
            None => size(0),
        };
        let right = match &r.end {
            Some(e) => Some(self.index_number(f, e)?),
            None => None,
        };
        let id = self.current(v, at)?;
        let s = &self.s.sequences[id];
        let len = s.len.clone();
        let string = s.string();
        let rev = s.revision;
        let right = right.unwrap_or_else(|| len.clone());
        let mut inside = self.compare(&left, &right, at)? != Greater
            && self.compare(&right, &len, at)? != Greater;
        if string && inside {
            inside = self.char_boundary(id, &left, at)? && self.char_boundary(id, &right, at)?;
            if !inside && !get {
                return self.panic_risk(at, "UTF8_BOUNDARY");
            }
        }
        if !inside {
            return if get {
                Ok(Val::sum("None", Val::Unit))
            } else {
                self.panic_risk(at, "OUT_OF_BOUNDS")
            };
        }
        let l = left.narrowed(&self.s);
        let value = if r.start.is_none() && r.end.is_none() {
            Val::View(id, rev)
        } else {
            // Slice windows do not own the backing memory.
            let Val::Int(span) = self.integer(&right, &left, &syn::parse_quote!(-), at)? else {
                return unknown(at, "DYNAMIC_RANGE");
            };
            Val::Window(id, rev, Box::new((l, span)))
        };
        Ok(if get { Val::sum("Some", value) } else { value })
    }

    pub(in crate::walk) fn has_projection_target(&self, e: &Expr) -> bool {
        match e {
            Expr::Index(i) => self.sequence_place(&i.expr).is_some(),
            Expr::Unary(u) if matches!(u.op, UnOp::Deref(_)) => {
                self.sequence_place(&u.expr).is_some() || self.box_place(&u.expr).is_some()
            }
            _ => false,
        }
    }

    fn updated(&mut self, left: Val, right: &Val, op: &BinOp, at: Span) -> Run {
        let (Val::Int(a), Val::Int(b)) = (left, right) else {
            return unknown(at, "ASSIGN_TYPE");
        };
        let op = Self::compound_op(op, at)?;
        self.integer(&a, b, &op, at)
    }

    pub(in crate::walk) fn store_projection(
        &mut self,
        f: &Function,
        e: &Expr,
        value: &Val,
        op: Option<&BinOp>,
        at: Span,
    ) -> Run<bool> {
        let (id, n) = match e {
            Expr::Index(i) => {
                let Some(v) = self.sequence_place(&i.expr) else {
                    return Ok(false);
                };
                self.checked_index(f, &v, i)?
            }
            Expr::Unary(u) if matches!(u.op, UnOp::Deref(_)) => {
                if let Some(v @ Val::Item(..)) = self.sequence_place(&u.expr) {
                    let id = self.current(&v, at)?;
                    let Val::Item(_, _, idx) = v else {
                        unreachable!()
                    };
                    (id, idx)
                } else {
                    if let Some(op) = op {
                        let Some(left) = self.box_read(&u.expr, at)? else {
                            return Ok(false);
                        };
                        let new = self.updated(left, value, op, at)?;
                        return self.box_write(&u.expr, &new, at);
                    }
                    return self.box_write(&u.expr, value, at);
                }
            }
            _ => return Ok(false),
        };
        // A projection still used through its original local binding observes
        // this write. Other outstanding projections retain the old revision.
        let target = match e {
            Expr::Index(i) => self.slot(&i.expr),
            Expr::Unary(u) => self.slot(&u.expr),
            _ => None,
        };
        let new = if let Some(op) = op {
            let old = self.element_read(id, &n, at)?;
            self.updated(old, value, op, at)?
        } else {
            self.element_value(id, value, at)?
        };
        let s = &mut self.s.sequences[id];
        s.revision += 1;
        s.writes.push((n, new));
        if let Some(slot) = target {
            match &mut self.s.locals[slot].1 {
                Val::Item(_, rev, _) | Val::View(_, rev) | Val::Window(_, rev, _) => {
                    *rev = s.revision
                }
                _ => (),
            }
        }
        Ok(true)
    }

    pub(super) fn copy_into(&mut self, f: &Function, v: &Val, e: &Expr, at: Span) -> Run {
        let arg = self.eval(f, e)?;
        let id = self.current(v, at)?;
        let s = &self.s.sequences[id];
        if !matches!(s.element(), Some(Field::Scalar(_))) {
            return unknown(at, "ELEMENT_COPY");
        }
        let n = match &arg {
            Val::Fixed(items)
                if self.program.rules == Rules::V10 && items.iter().all(Val::scalar_copy) =>
            {
                size(items.len() as i128)
            }
            Val::Slice(key, _) => Num::len(key),
            Val::Bytes(n) => size(*n as i128),
            Val::Sequence(_, false) | Val::View(..) => {
                let source = self.current(&arg, at)?;
                if id == source {
                    return unknown(at, "OVERLAPPING_MUT");
                }
                self.s.sequences[source].len.clone()
            }
            _ => return unknown(at, "SLICE_RECEIVER"),
        };
        let len = if let Val::Window(_, _, range) = v {
            range.1.clone()
        } else {
            s.len.clone()
        };
        if self.compare(&len, &n, at)? != Equal {
            return self.panic_risk(at, "LENGTH_MISMATCH");
        }
        if let Val::Fixed(items) = arg {
            // Preserve both copied values and untouched cells. A window
            // writes relative to its origin, never the start of its owner.
            let start = match v {
                Val::Window(_, _, range) => range.0.narrowed(&self.s),
                _ => size(0),
            };
            self.commit_copy(id, &start, items, at)?;
            return Ok(Val::Unit);
        }
        let s = &mut self.s.sequences[id];
        s.revision += 1;
        s.writes.clear();
        self.s.approximate = true;
        Ok(Val::Unit)
    }
}

impl Machine<'_> {
    // A shared row of an unmodified nested Vec has an independent length.
    // The outer length bounds only the row index. Repeated projections may
    // alias, so no concrete witness may rely on their independence.
    pub(in crate::walk) fn nested_slice(
        &mut self,
        f: &Function,
        v: &Val,
        i: &ExprIndex,
    ) -> Run<Option<Val>> {
        if !matches!(v, Val::Sequence(_, false) | Val::View(..))
            || matches!(&*i.index, Expr::Range(_))
        {
            return Ok(None);
        }
        let id = self.current(v, i.span())?;
        let Some(Field::Vec(inner)) = self.s.sequences[id].element() else {
            return Ok(None);
        };
        let Field::Scalar(ty) = inner.as_ref() else {
            return Ok(None);
        };
        if Num::named(ty, "").is_none() || self.s.sequences[id].revision != 0 {
            return unknown(i.span(), "ITERATOR_ELEMENT");
        }
        let ty = ty.clone();
        let width = self.program.element_width(inner).ok_or(Signal::Stop(
            "UNKNOWN",
            "ELEMENT_LAYOUT",
            i.span(),
        ))?;
        self.checked_index(f, v, i)?;
        if self.s.sequences[id].revision != 0 {
            return unknown(i.span(), "STALE_PROJECTION");
        }
        if !self.s.projected_rows.insert(id) {
            self.s.approximate = true
        }
        let key = self.s.domain.fresh("row");
        self.s
            .domain
            .intern(&format!("{key}.len"), 0, isize::MAX as i128 / width as i128)
            .map_err(gap(i.span()))?;
        Ok(Some(Val::Slice(key, Kind::Integer(ty))))
    }
}
