//! Intrinsics selected only for built-in unsigned types, never by method text alone.
use super::*;
impl Machine<'_> {
    pub(in crate::walk) fn bits(&mut self, n: Num, name: &str, at: Span) -> Run {
        let x = n.narrowed(&self.s);
        let Some((0, max)) = x.bounds else {
            return unknown(at, "UNSIGNED_ONLY");
        };
        let bits = max.count_ones();
        let zeros = |v: i128| v.leading_zeros() - (128 - bits);
        if x.exact() {
            let result = if name == "count_ones" {
                x.low.count_ones()
            } else {
                zeros(x.low)
            };
            return Ok(Val::Int(Num::constant(result as i128).typed("u32")));
        }
        let key = format!("@{name}({})", x.label());
        let mut out = Num::named("u32", &key).unwrap();
        if name == "leading_zeros" {
            out.low = zeros(x.high) as i128;
            out.high = zeros(x.low) as i128;
        } else {
            out.low = i128::from(x.low > 0);
            out.high = (bits - zeros(x.high)) as i128;
        }
        if x.term.is_none() || x.low != 0 || x.high != max {
            // A partial interval may have holes in the derived range.
            out.term = None;
        }
        Ok(Val::Int(out))
    }
    pub(in crate::walk) fn checked_factor(&mut self, n: Num, b: Num, name: &str, at: Span) -> Run {
        let a = n.narrowed(&self.s);
        let b = b.narrowed(&self.s);
        let Some(bounds @ (0, hi)) = a.bounds else {
            return unknown(at, "UNSIGNED_ONLY");
        };
        if b.low < 0 || b.high > hi {
            return unknown(at, "INTEGER_WIDTH");
        }
        let none = Ok(Val::sum("None", Val::Unit));
        let result = if name == "checked_div" {
            if self.compare(&b, &Num::constant(0), at)? == Equal {
                return none;
            }
            let b = b.narrowed(&self.s);
            if b.low <= 0 {
                return unknown(at, "UNPROVEN_DIVISOR");
            }
            if b.exact() && b.low == 1 {
                a
            } else {
                Num {
                    low: a.low / b.high,
                    high: a.high / b.low,
                    term: None,
                    bounds: Some(bounds),
                }
            }
        } else {
            let (x, k) = if b.exact() {
                (a, b.low)
            } else if a.exact() {
                (b, a.low)
            } else {
                return unknown(at, "NON_CONSTANT_FACTOR");
            };
            if k > 0 && self.compare(&x, &Num::constant(hi / k), at)? == Greater {
                return none;
            }
            let x = x.narrowed(&self.s);
            if k == 1 {
                x
            } else {
                Num {
                    low: x.low * k,
                    high: x.high * k,
                    term: None,
                    bounds: Some(bounds),
                }
            }
        };
        Ok(Val::sum("Some", Val::Int(result)))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unsigned_u8_matches_rust_exhaustively() {
        let p = Index {
            rules: crate::Rules::V02,
            ..Index::default()
        };
        let mut m = Machine {
            program: &p,
            s: Frame::default(),
        };
        let at = Span::call_site();
        let num = |x: u8| Num::constant(x as i128).typed("u8");
        for x in 0u8..=255 {
            for (op, truth) in [
                ("count_ones", x.count_ones()),
                ("leading_zeros", x.leading_zeros()),
            ] {
                let Ok(Val::Int(value)) = m.bits(num(x), op, at) else {
                    panic!()
                };
                assert_eq!((value.low, value.high), (truth as i128, truth as i128));
            }
            for y in 0u8..=255 {
                for (op, truth) in [
                    ("checked_mul", x.checked_mul(y)),
                    ("checked_div", x.checked_div(y)),
                ] {
                    let Ok(Val::Sum(tag, payload)) = m.checked_factor(num(x), num(y), op, at)
                    else {
                        panic!()
                    };
                    match (truth, tag, *payload) {
                        (None, "None", Val::Unit) => (),
                        (Some(z), "Some", Val::Int(value)) => {
                            assert_eq!((value.low, value.high), (z as i128, z as i128))
                        }
                        _ => panic!("summary mismatch"),
                    }
                }
            }
        }
    }
}
