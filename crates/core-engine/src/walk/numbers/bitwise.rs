//! Rust primitive bit operations. The RHS of a shift can have a different
//! integer type and never determines the result width or signedness.
use super::*;

fn inside(n: &Num, (min, max): (i128, i128)) -> bool {
    n.low >= min && n.high <= max && n.low <= n.high
}

// A derived range has no difference coordinate. In particular, folding a
// mask does not preserve the old variable's equality facts.
fn derived(low: i128, high: i128, bounds: Option<(i128, i128)>) -> Val {
    Val::Int(Num {
        low,
        high,
        term: None,
        bounds,
    })
}

impl Machine<'_> {
    pub(in crate::walk) fn bit_not(&self, n: &Num, at: Span) -> Run {
        let n = n.narrowed(&self.s);
        let Some(bounds @ (min, max)) = n.bounds else {
            return unknown(at, "UNTYPED_ARITHMETIC");
        };
        if !inside(&n, bounds) {
            return unknown(at, "INTEGER_WIDTH");
        }
        // min + max is -1 for signed types and the bit mask for unsigned.
        Ok(derived(min + max - n.high, min + max - n.low, n.bounds))
    }

    pub(super) fn bit_operation(&self, a: &Num, b: &Num, op: &BinOp, at: Span) -> Run {
        let Some(bounds @ (min, max)) = a.bounds.or(b.bounds) else {
            return unknown(at, "UNTYPED_ARITHMETIC");
        };
        if !inside(a, bounds)
            || !inside(b, bounds)
            || a.bounds.is_some_and(|s| s != bounds)
            || b.bounds.is_some_and(|s| s != bounds)
        {
            return unknown(at, "INTEGER_WIDTH");
        }
        let (low, high) = if a.exact() && b.exact() {
            let k = match op {
                BinOp::BitAnd(_) => a.low & b.low,
                BinOp::BitOr(_) => a.low | b.low,
                BinOp::BitXor(_) => a.low ^ b.low,
                _ => return unknown(at, "UNMODELED_ARITHMETIC"),
            };
            (k, k)
        } else if matches!(op, BinOp::BitAnd(_)) && (a.low >= 0 || b.low >= 0) {
            let cap = |n: &Num| if n.low >= 0 { n.high } else { max };
            (0, cap(a).min(cap(b)))
        } else {
            (min, max)
        };
        Ok(derived(low, high, Some(bounds)))
    }

    pub(super) fn bit_shift(&mut self, a: &Num, b: &Num, left: bool, at: Span) -> Run {
        let Some(bounds) = a.bounds else {
            // The same exact result for every legal inferred integer type.
            // Do not default a local to i32 before Rust's inference is known.
            if a.exact() && b.exact() && (0..=127).contains(&a.low) && (0..8).contains(&b.low) {
                let v = if left { a.low << b.low } else { a.low >> b.low };
                if v <= 127 {
                    return Ok(Val::Int(Num::constant(v)));
                }
            }
            return unknown(at, "UNTYPED_ARITHMETIC");
        };
        if !inside(a, bounds) || b.bounds.is_some_and(|r| !inside(b, r)) {
            return unknown(at, "INTEGER_WIDTH");
        }
        let width = i128::from((bounds.1 - bounds.0).count_ones());
        if b.low < 0 || b.high >= width {
            // An endpoint of an exact difference projection is attainable.
            // A derived interval or a residual sum may have holes.
            if !b.exact()
                && (!self.s.domain.only_differences()
                    || b.term.as_ref().is_none_or(|t| t.key.starts_with('@')))
            {
                return unknown(at, "SHIFT_RANGE");
            }
            let count = if b.low < 0 { b.low } else { b.high };
            self.s
                .trace
                .push(format!("shift {}={count} outside 0..{width}", b.label()));
            return self.panic_risk(at, "SHIFT_OUT_OF_RANGE");
        }

        // Inputs up to 64 bits, count at most 63. i128 contains even the
        // untruncated product. Signed >> on i128 sign-extends as in Rust.
        // For fixed count the result is monotone in the LHS. For each LHS
        // endpoint the count's two endpoints enclose all intermediate values.
        let mut low = i128::MAX;
        let mut high = i128::MIN;
        for x in [a.low, a.high] {
            for n in [b.low, b.high] {
                let v = if left { x << n } else { x >> n };
                low = low.min(v);
                high = high.max(v);
            }
        }
        if low < bounds.0 || high > bounds.1 {
            // Left shifts discarding high bits are outside this subset.
            // This is not an invalid shift count or a panic.
            return unknown(at, "UNMODELED_ARITHMETIC");
        }
        Ok(derived(low, high, a.bounds))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn byte_shifts_agree_with_rust_for_every_lossless_operand_and_count() {
        let index = Index {
            rules: Rules::V06,
            ..Index::default()
        };
        let mut machine = Machine {
            program: &index,
            s: Frame::default(),
        };
        macro_rules! verify {
            ($ty:ty) => {
                for x in <$ty>::MIN..=<$ty>::MAX {
                    let a = Num::constant(i128::from(x)).typed(stringify!($ty));
                    for n in 0..8u32 {
                        let b = Num::constant(i128::from(n)).typed("u32");
                        for left in [true, false] {
                            let result = machine.bit_shift(&a, &b, left, Span::call_site());
                            if left && (x << n) >> n != x {
                                assert!(matches!(result, Err(Signal::Stop("UNKNOWN", "UNMODELED_ARITHMETIC", _))));
                            } else {
                                let expected = if left { x << n } else { x >> n };
                                assert!(matches!(result, Ok(Val::Int(y)) if y.exact() && y.low == i128::from(expected) && y.range_width()==a.range_width()));
                            }
                        }
                    }
                }
            };
        }
        verify!(i8);
        verify!(u8);
    }
}
