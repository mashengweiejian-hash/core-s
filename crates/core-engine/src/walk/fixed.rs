//! Copy-only, rank one or two. Each split constrains the symbolic
//! subscript itself. The bound limits representation size, never the input.
use super::*;
use crate::layout::{array_len, fixed_array};
use std::cmp::Ordering::{Equal, Less};

const CELLS: usize = 256;

fn fits(rows: usize, cols: usize) -> bool {
    rows <= CELLS && cols <= CELLS && rows * cols <= CELLS
}

fn shape(v: &Val) -> Option<(usize, usize)> {
    match v {
        Val::Int(_) => Some((0, 1)),
        Val::Fixed(a) if a.len() <= CELLS && a.iter().all(|x| matches!(x, Val::Int(_))) => {
            Some((1, a.len()))
        }
        _ => None,
    }
}

fn scalar_width(v: &Val) -> Option<&Num> {
    match v {
        Val::Int(n) if n.range_width().is_some() => Some(n),
        Val::Fixed(a) => a.iter().find_map(scalar_width),
        _ => None,
    }
}

fn type_copy(v: &mut Val, width: &Num, at: Span) -> Run<()> {
    match v {
        Val::Int(n) => *n = n.clone().with_width_of(width, at)?,
        Val::Fixed(a) => {
            for x in a {
                type_copy(x, width, at)?;
            }
        }
        _ => return unknown(at, "FIXED_ELEMENT"),
    }
    Ok(())
}

// Only direct bindings to one live local or one declared aggregate field.
// A borrowed place carries no copy of the cells and cannot be returned.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum Place {
    Local(usize),
    Field(usize, usize),
}

impl Machine<'_> {
    pub(super) fn fixed_place(&self, e: &Expr) -> Option<Place> {
        match e {
            Expr::Paren(p) => self.fixed_place(&p.expr),
            Expr::Reference(r) if r.mutability.is_some() => self.fixed_place(&r.expr),
            Expr::Unary(u) if matches!(u.op, syn::UnOp::Deref(_)) => {
                if let Expr::Reference(r) = &*u.expr {
                    r.mutability?;
                    return self.fixed_place(&r.expr);
                }
                match self.s.locals[self.slot(&u.expr)?].1 {
                    Val::FixedLoan(p) => Some(p),
                    _ => None,
                }
            }
            Expr::Field(field) => {
                let id = self.data_place(&field.base)?;
                let name = aggregates::member(&field.member);
                let index = self.s.data[id]
                    .fields
                    .iter()
                    .position(|(key, v)| *key == name && matches!(v, Val::Fixed(_)))?;
                Some(Place::Field(id, index))
            }
            _ => {
                let slot = self.slot(e)?;
                match &self.s.locals[slot].1 {
                    Val::Fixed(cells) if cells.iter().all(Val::scalar_copy) => {
                        Some(Place::Local(slot))
                    }
                    Val::FixedLoan(p) => Some(*p),
                    _ => None,
                }
            }
        }
    }

    pub(super) fn cells_mut(&mut self, place: Place, at: Span) -> Run<&mut [Val]> {
        let target = match place {
            Place::Local(i) => self.s.locals.get_mut(i),
            Place::Field(i, j) => self.s.data.get_mut(i).and_then(|d| d.fields.get_mut(j)),
        };
        match target {
            Some((_, Val::Fixed(cells))) if cells.iter().all(Val::scalar_copy) => Ok(cells),
            _ => unknown(at, "ARRAY_WRITE"),
        }
    }

    // Only a direct &mut binding or argument may create this loan. An
    // arbitrary expression selecting a referent must not manufacture one.
    pub(super) fn binding_value(&mut self, f: &Function, e: &Expr, used: bool) -> Run {
        if self.program.rules == Rules::V10 {
            if let Expr::Reference(r) = e {
                if r.mutability.is_some() {
                    if let Some(p) = self.fixed_place(&r.expr) {
                        self.tick(e.span())?;
                        self.cells_mut(p, e.span())?;
                        return Ok(Val::FixedLoan(p));
                    }
                }
            }
        }
        self.eval_value(f, e, used)
    }

    pub(super) fn fixed_index(&mut self, f: &Function, i: &syn::ExprIndex, p: Place) -> Run<Num> {
        let index = self.index_number(f, &i.index)?;
        if self.fixed_place(&i.expr) != Some(p) {
            return unknown(i.span(), "ARRAY_WRITE");
        }
        Ok(index)
    }

    pub(super) fn matrix_input(&mut self, a: &syn::TypeArray, key: &str) -> Run {
        let (Some(rows), Some((ty, cols))) = (array_len(&a.len), fixed_array(&a.elem)) else {
            return unknown(a.span(), "MATRIX_LAYOUT");
        };
        if !fits(rows, cols) {
            return unknown(a.span(), "MATRIX_LAYOUT");
        }
        let mut matrix = Vec::with_capacity(rows);
        for i in 0..rows {
            let mut row = Vec::with_capacity(cols);
            for j in 0..cols {
                self.tick(a.span())?;
                let Some(n) = Num::named(&ty, &format!("{key}[{i}][{j}]")) else {
                    return unknown(a.span(), "MATRIX_ELEMENT");
                };
                row.push(Val::Int(n));
            }
            matrix.push(Val::Fixed(row));
        }
        Ok(Val::Fixed(matrix))
    }

    pub(super) fn fixed_literal(&mut self, f: &Function, e: &Expr) -> Run {
        let at = e.span();
        let mut items = match e {
            Expr::Repeat(r) => {
                let len = if self.program.rules == Rules::V10 {
                    self.program.dimension(&f.module, &r.len, 0)
                } else {
                    array_len(&r.len)
                };
                let Some(len) = len else {
                    return unknown(at, "FIXED_LENGTH");
                };
                // A non-const operand runs exactly once, even at length zero.
                let value = self.eval(f, &r.expr)?;
                if self.program.rules == Rules::V10 && len <= CELLS && matches!(value, Val::Bool(_))
                {
                    return Ok(Val::Fixed(vec![value; len]));
                }
                if !shape(&value).is_some_and(|(_, cols)| fits(len, cols)) {
                    return unknown(at, "FIXED_SHAPE");
                }
                vec![value; len]
            }
            Expr::Array(a) if a.elems.len() <= CELLS => {
                let mut items = Vec::new();
                for expr in &a.elems {
                    let value = self.eval(f, expr)?;
                    let Some(dim) = shape(&value) else {
                        return unknown(at, "FIXED_ELEMENT");
                    };
                    if !fits(a.elems.len(), dim.1)
                        || items.first().is_some_and(|v| shape(v) != Some(dim))
                    {
                        return unknown(at, "FIXED_SHAPE");
                    }
                    items.push(value);
                }
                items
            }
            _ => return unknown(at, "FIXED_LENGTH"),
        };
        // Integer inference can be anchored in a different row. Untyped
        // rows stay pending until the enclosing literal supplies the width.
        if let Some(width) = items.iter().find_map(scalar_width).cloned() {
            for v in &mut items {
                type_copy(v, &width, at)?;
            }
        }
        Ok(Val::Fixed(items))
    }

    pub(super) fn store_fixed(
        &mut self,
        place: Place,
        len: usize,
        index: &Num,
        mut rhs: Val,
        at: Span,
    ) -> Run {
        // Split off both the one-past and greater cases before choosing
        // any in-range slot, even if some other path can complete safely.
        if self.compare(index, &Num::constant(len as i128), at)? != Less {
            return self.panic_risk(at, "OUT_OF_BOUNDS");
        }
        let n = index.narrowed(&self.s);
        let pos = if n.exact() {
            n.low as usize
        } else {
            // One fork across the remaining bounded positions. Bind the
            // index itself so a later read through the same term agrees.
            if n.low < 0 || n.high >= len as i128 || n.low > n.high {
                return unknown(at, "ARRAY_WRITE");
            }
            let k = n.low + self.choose((n.high - n.low + 1) as usize)? as i128;
            let (x, y) = self.points(&n, &Num::constant(k), at)?;
            self.s
                .domain
                .assume(x, y, Equal)
                .map_err(|why| Signal::Stop("UNKNOWN", why, at))?;
            self.s.trace.push(format!("write index = {k}"));
            k as usize
        };
        let items = self.cells_mut(place, at)?;
        if items.len() != len
            || pos >= len
            || !rhs.scalar_copy()
            || std::mem::discriminant(&items[pos]) != std::mem::discriminant(&rhs)
        {
            return unknown(at, "ARRAY_WRITE");
        }
        if let (Val::Int(old), Val::Int(new)) = (&items[pos], &mut rhs) {
            // A repeat literal may get its first width from this store.
            // All its cells share one type, including the untouched ones.
            if new.low > new.high {
                return unknown(at, "ARRAY_WRITE");
            }
            let width = if old.range_width().is_some() {
                Some(old)
            } else if new.range_width().is_some() {
                Some(&*new)
            } else {
                None
            }
            .or_else(|| items.iter().find_map(scalar_width))
            .cloned();
            if let Some(width) = width {
                let invalid = |_| Signal::Stop("UNKNOWN", "ARRAY_WRITE", at);
                *new = new.clone().with_width_of(&width, at).map_err(invalid)?;
                if items
                    .iter()
                    .any(|v| matches!(v, Val::Int(n) if n.range_width().is_none()))
                {
                    for item in items.iter_mut() {
                        type_copy(item, &width, at).map_err(invalid)?;
                    }
                }
            } else if !new.exact() || !new.fits(Some((0, 127))) {
                // No width witness yet. Only a literal representable in
                // every primitive integer type can remain pending.
                return unknown(at, "ARRAY_WRITE");
            }
        }
        items[pos] = rhs;
        Ok(Val::Unit)
    }

    pub(super) fn fixed_read(&mut self, items: &[Val], index: &Num, at: Span) -> Run {
        if index.low < 0 {
            return unknown(at, "INDEX_TYPE");
        }
        let n = index.typed("usize");
        if self.compare(&n, &Num::constant(items.len() as i128), at)? != Less {
            return self.panic_risk(at, "OUT_OF_BOUNDS");
        }
        // Unsuffixed exact constants in the intersection of the integer
        // ranges need no assumed width for reads or comparisons. Keep the
        // bounds pending, so untyped arithmetic still fails closed.
        if items.iter().any(|v| {
            matches!(v,Val::Int(x) if x.range_width().is_none()
                && (self.program.rules != Rules::V10 || !x.exact() || !x.fits(Some((0,127)))))
        }) {
            return unknown(at, "FIXED_ELEMENT_WIDTH");
        }
        let pos = n.narrowed(&self.s);
        if pos.exact() {
            return Ok(items[pos.low as usize].clone());
        }
        for (j, v) in items.iter().enumerate() {
            if self.compare(&n, &Num::constant(j as i128), at)? == Equal {
                return Ok(v.clone());
            }
        }
        unknown(at, "FIXED_INDEX")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fixed_shapes_are_bounded_before_expansion() {
        assert!(fits(4, 4) && fits(0, 8) && fits(16, 16));
        assert!(!fits(17, 16) && !fits(usize::MAX, usize::MAX));
        let row = Val::Fixed(vec![Val::Int(Num::constant(1)); 4]);
        assert_eq!(shape(&row), Some((1, 4)));
        assert_eq!(shape(&Val::Fixed(vec![row])), None);
        assert_eq!(shape(&Val::Boxed(1)), None);
    }
    #[test]
    fn fixed_width_flows_between_rows() {
        let mut m = Val::Fixed(vec![Val::Fixed(vec![Val::Int(Num::constant(255))])]);
        let width = Num::constant(1).typed("u8");
        assert!(type_copy(&mut m, &width, Span::call_site()).is_ok());
        assert_eq!(scalar_width(&m).unwrap().range_width(), Some((0, 255)));
        assert!(type_copy(&mut m, &width.typed("u16"), Span::call_site()).is_err());
    }
    #[test]
    fn fixed_slots_require_literal_length_and_primitive_type() {
        assert_eq!(
            fixed_array(&syn::parse_quote!([u64; 8])),
            Some(("u64".into(), 8))
        );
        assert_eq!(
            fixed_array(&syn::parse_quote!([u8; 0])),
            Some(("u8".into(), 0))
        );
        assert!(fixed_array(&syn::parse_quote!([u64; N])).is_none());
        assert!(fixed_array(&syn::parse_quote!([Option<u8>; 4])).is_none());
        assert!(fixed_array(&syn::parse_quote!([u128; 1])).is_none());
    }
}
