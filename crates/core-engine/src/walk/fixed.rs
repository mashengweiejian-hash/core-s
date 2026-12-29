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

impl Machine<'_> {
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
                let Some(len) = array_len(&r.len) else {
                    return unknown(at, "FIXED_LENGTH");
                };
                // A non-const operand runs exactly once, even at length zero.
                let value = self.eval(f, &r.expr)?;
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
        slot: usize,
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
        let Val::Fixed(items) = &mut self.s.locals[slot].1 else {
            return unknown(at, "ARRAY_WRITE");
        };
        if items.len() != len {
            return unknown(at, "ARRAY_WRITE");
        }
        let Some(cell) = items.get_mut(pos) else {
            return unknown(at, "ARRAY_WRITE");
        };
        if !cell.scalar_copy() || std::mem::discriminant(cell) != std::mem::discriminant(&rhs) {
            return unknown(at, "ARRAY_WRITE");
        }
        if let (Val::Int(old), Val::Int(new)) = (&*cell, &mut rhs) {
            *new = new
                .clone()
                .with_width_of(old, at)
                .map_err(|_| Signal::Stop("UNKNOWN", "ARRAY_WRITE", at))?;
        }
        *cell = rhs;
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
        if items
            .iter()
            .any(|v| matches!(v,Val::Int(x) if x.range_width().is_none()))
        {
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
