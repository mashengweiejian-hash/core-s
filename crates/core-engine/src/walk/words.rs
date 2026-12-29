//! Stable integer conversions. Work in biased unsigned order so the signed
//! endpoints and the span of the entire u128 domain fit without overflow.
use super::*;
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Wide {
    key: Option<String>,
    signed: bool,
    first: u128,
    span: u128,
}

fn width(name: &str) -> Option<(u32, bool)> {
    let bits = match name {
        "usize" | "isize" => 64,
        "i8" | "u8" => 8,
        "i16" | "u16" => 16,
        "i32" | "u32" => 32,
        "i64" | "u64" => 64,
        "i128" | "u128" => 128,
        _ => return None,
    };
    Some((bits, name.starts_with('i')))
}
fn mask(bits: u32) -> u128 {
    u128::MAX >> (128 - bits)
}
fn bias(bits: u32, signed: bool) -> u128 {
    if signed {
        1u128 << (bits - 1)
    } else {
        0
    }
}
fn segments(raw: u128, span: u128, bits: u32, signed: bool) -> Vec<(u128, u128)> {
    let last = mask(bits);
    let sign = bias(bits, signed);
    if span >= last {
        return vec![(sign, last)];
    }
    let start = (raw & last) ^ sign;
    let room = last - start;
    if span <= room {
        vec![(start ^ sign, span)]
    } else {
        vec![(start ^ sign, room), (sign, span - room - 1)]
    }
}
fn signed_value(raw: u128, bits: u32, sign: bool) -> i128 {
    let shift = 128 - bits;
    if sign {
        ((raw << shift) as i128) >> shift
    } else {
        raw as i128
    }
}
pub(crate) fn byte_ctor(path: &syn::Path) -> Option<(String, bool)> {
    if path.leading_colon.is_some()
        || path.segments.len() != 2
        || path.segments.iter().any(|s| !s.arguments.is_none())
    {
        return None;
    }
    let ty = path.segments[0].ident.to_string();
    width(&ty)?;
    let little = match path.segments[1].ident.to_string().as_str() {
        "from_le_bytes" => true,
        "from_be_bytes" => false,
        _ => return None,
    };
    Some((ty, little))
}
pub(super) fn wide_input(signed: bool, key: &str) -> Val {
    Val::Wide(Box::new(Wide {
        key: Some(key.to_owned()),
        signed,
        first: bias(128, signed),
        span: u128::MAX,
    }))
}
pub(super) fn wide_literal(v: u128, signed: bool) -> Val {
    Val::Wide(Box::new(Wide {
        key: None,
        signed,
        first: v,
        span: 0,
    }))
}
impl Wide {
    // Intersections are taken in signed order, including i128::MIN.
    fn ordered(&self, s: &Frame) -> (u128, u128) {
        if let Some(bound) = self.key.as_ref().and_then(|k| s.wide_bounds.get(k)) {
            return *bound;
        }
        let lo = self.first ^ bias(128, self.signed);
        (lo, lo + self.span)
    }
    fn range(&self, s: &Frame) -> (u128, u128) {
        let (lo, hi) = self.ordered(s);
        (lo ^ bias(128, self.signed), hi - lo)
    }
}
impl Machine<'_> {
    pub(super) fn wide_compare(&mut self, a: &Val, b: &Val, at: Span) -> Run<std::cmp::Ordering> {
        use std::cmp::Ordering::{Equal, Greater, Less};
        let (w, other, reverse) = match (a, b) {
            (Val::Wide(w), other) => (w, other, false),
            (other, Val::Wide(w)) => (w, other, true),
            _ => return unknown(at, "WIDE_TYPE"),
        };
        let sign = bias(128, w.signed);
        let (mut lo, mut hi) = w.ordered(&self.s);
        let (mut first, mut last) = match other {
            Val::Wide(y) if y.signed == w.signed => {
                if w.key.is_some() && w.key == y.key {
                    return Ok(Equal);
                }
                y.ordered(&self.s)
            }
            Val::Int(n) if n.exact() && n.range_width().is_none() && (w.signed || n.low >= 0) => {
                let x = (n.low as u128) ^ sign;
                (x, x)
            }
            _ => return unknown(at, "WIDE_TYPE"),
        };
        let mut slot = w.key.as_ref();
        let mut reverse = reverse;
        if lo == hi && first != last {
            std::mem::swap(&mut lo, &mut first);
            std::mem::swap(&mut hi, &mut last);
            reverse = !reverse;
            slot = match other {
                Val::Wide(y) => y.key.as_ref(),
                _ => None,
            };
        }
        let order = if hi < first {
            Less
        } else if lo > last {
            Greater
        } else if lo == hi && first == last {
            Equal
        } else if let (Some(key), true) = (slot, first == last) {
            let mut choices = vec![(Equal, first, first)];
            if lo < first {
                choices.push((Less, lo, first - 1));
            }
            if hi > first {
                choices.push((Greater, first + 1, hi));
            }
            let (ord, start, end) = choices[self.choose(choices.len())?];
            self.s.wide_bounds.insert(key.clone(), (start, end));
            self.s
                .trace
                .push(format!("{key} {ord:?} bits={:#x}", first ^ sign));
            ord
        } else {
            return unknown(at, "WIDE_RELATION");
        };
        Ok(if reverse { order.reverse() } else { order })
    }

    fn interval(&mut self, ty: &str, lo: i128, hi: i128, at: Span) -> Run {
        let key = self.s.domain.fresh("integer");
        let Some(mut n) = Num::named(ty, &key) else {
            return unknown(at, "INTEGER_WIDTH");
        };
        if lo < n.low || hi > n.high || lo > hi {
            return unknown(at, "INTEGER_WIDTH");
        }
        n.low = lo;
        n.high = hi;
        Ok(Val::Int(n))
    }
    pub(super) fn primitive_cast(&mut self, f: &Function, c: &syn::ExprCast) -> Run {
        let value = self.eval(f, &c.expr)?;
        let at = c.span();
        let Type::Path(t) = c.ty.as_ref() else {
            return unknown(at, "CAST_TYPE");
        };
        let Some(name) = t.path.get_ident().filter(|_| t.qself.is_none()) else {
            return unknown(at, "CAST_TYPE");
        };
        let ty = name.to_string();
        let Some((bits, sign)) = width(&ty) else {
            return unknown(at, "CAST_TYPE");
        };
        let (raw, span, source) = match value {
            Val::Int(n) => {
                let x = n.narrowed(&self.s);
                if !x.fits(None)
                    || (x.range_width().is_none()
                        && (x.low < i32::MIN as i128 || x.high > i32::MAX as i128))
                {
                    return unknown(at, "CAST_SOURCE");
                }
                (x.low as u128, x.high.abs_diff(x.low), Some(x))
            }
            Val::Bool(b) => (u128::from(b), 0, None),
            Val::Wide(w) => {
                let (raw, span) = w.range(&self.s);
                (raw, span, None)
            }
            _ => return unknown(at, "CAST_SOURCE"),
        };
        // For a bijective full-width reinterpretation keep both halves
        // tied to the original coordinate, even when the image is full.
        let parts =
            if source.is_some() && span == mask(bits) && raw & mask(bits) != bias(bits, sign) {
                let start = (raw & mask(bits)) ^ bias(bits, sign);
                vec![
                    (raw & mask(bits), span - start),
                    (bias(bits, sign), start - 1),
                ]
            } else {
                segments(raw, span, bits, sign)
            };
        let (first, distance) = parts[self.choose(parts.len())?];
        if bits == 128 {
            return Ok(Val::Wide(Box::new(Wide {
                key: None,
                signed: sign,
                first,
                span: distance,
            })));
        }
        let low = signed_value(first, bits, sign);
        let high = low + distance as i128;
        self.s.trace.push(format!("cast {ty} -> [{low},{high}]"));
        if let Some(x) = source {
            if span <= mask(bits) {
                let skip = first.wrapping_sub(raw) & mask(bits);
                let start = x.low + skip as i128;
                let end = start + distance as i128;
                return self.cast_segment(x, start, end, low, &ty, at);
            }
            if !x.exact() {
                self.s.trace.push(format!("modulo 2^{bits}"));
            }
        }
        self.interval(&ty, low, high, at)
    }

    pub(super) fn serialize_integer(&mut self, v: Val, little: bool, at: Span) -> Run {
        let (first, span, bits) = match v {
            Val::Int(n) => {
                let x = n.narrowed(&self.s);
                let Some((lo, hi)) = x.range_width() else {
                    return unknown(at, "INTEGER_WIDTH");
                };
                let bits = hi.abs_diff(lo).count_ones();
                if !matches!(bits, 8 | 16 | 32 | 64) || !x.fits(None) {
                    return unknown(at, "INTEGER_WIDTH");
                }
                (x.low as u128, x.high.abs_diff(x.low), bits)
            }
            Val::Wide(x) => {
                let (raw, span) = x.range(&self.s);
                (raw, span, 128)
            }
            _ => return unknown(at, "BYTE_RECEIVER"),
        };
        let mut bytes = Vec::new();
        for i in 0..bits / 8 {
            let shift = i * 8;
            let offset = first & ((1u128 << shift) - 1);
            let range = if shift == 0 {
                span
            } else {
                (span >> shift) + ((offset + (span & ((1u128 << shift) - 1))) >> shift)
            };
            let parts = segments(first >> shift, range, 8, false);
            let (base, len) = parts[self.choose(parts.len())?];
            bytes.push(self.interval("u8", base as i128, (base + len) as i128, at)?);
        }
        if !little {
            bytes.reverse();
        }
        Ok(Val::Fixed(bytes))
    }

    pub(super) fn decode_integer(&mut self, ty: &str, little: bool, value: &Val, at: Span) -> Run {
        let Some((bits, sign)) = width(ty) else {
            return unknown(at, "BYTE_TYPE");
        };
        let Val::Fixed(bytes) = value else {
            return unknown(at, "BYTE_ARRAY");
        };
        if bytes.len() != bits as usize / 8 {
            return unknown(at, "BYTE_LENGTH");
        }
        let (mut lo, mut hi) = (0u128, 0u128);
        for (i, byte) in bytes.iter().enumerate() {
            let Val::Int(n) = byte else {
                return unknown(at, "BYTE_ELEMENT");
            };
            let n = n.narrowed(&self.s);
            if n.low < 0 || n.high > 255 {
                return unknown(at, "BYTE_ELEMENT");
            }
            let shift = 8 * if little { i } else { bytes.len() - i - 1 };
            lo |= (n.low as u128) << shift;
            hi |= (n.high as u128) << shift;
        }
        let parts = segments(lo, hi - lo, bits, sign);
        let (first, span) = parts[self.choose(parts.len())?];
        if bits == 128 {
            if lo != hi && !contiguous_bytes(lo, hi) {
                self.s.approximate = true;
            }
            return Ok(Val::Wide(Box::new(Wide {
                key: None,
                signed: sign,
                first,
                span,
            })));
        }
        let start = signed_value(first, bits, sign);
        if !contiguous_bytes(lo, hi) {
            self.s.approximate = true;
        }
        self.interval(ty, start, start + span as i128, at)
    }
}
fn contiguous_bytes(lo: u128, hi: u128) -> bool {
    if lo == hi {
        return true;
    }
    let first_changed = (hi ^ lo).ilog2() / 8;
    let lower = (1u128 << (8 * first_changed)) - 1;
    lo & lower == 0 && hi & lower == lower
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn intervals_match_native_integer_conversions() {
        for start in -260i32..=260 {
            for span in [0u128, 1, 2, 127, 254, 255, 256, 511] {
                for signed in [false, true] {
                    let observed: BTreeSet<_> = segments(start as u128, span, 8, signed)
                        .into_iter()
                        .flat_map(|(raw, length)| {
                            let low = signed_value(raw, 8, signed);
                            low..=low + length as i128
                        })
                        .collect();
                    let expected: BTreeSet<_> = (start..=start + span as i32)
                        .map(|v| {
                            if signed {
                                i128::from(v as i8)
                            } else {
                                i128::from(v as u8)
                            }
                        })
                        .collect();
                    assert_eq!(observed, expected);
                }
            }
        }
    }
    #[test]
    fn wide_bounds_keep_signed_endpoints_and_byte_holes() {
        let mut s = Frame::default();
        let Val::Wide(x) = wide_input(true, "x") else {
            unreachable!()
        };
        assert_eq!(x.range(&s), (1 << 127, u128::MAX));
        s.wide_bounds.insert("x".into(), (0, 1));
        assert_eq!(x.range(&s), (i128::MIN as u128, 1));
        assert!(contiguous_bytes(0x1200, 0x14ff));
        assert!(!contiguous_bytes(0x1201, 0x14ff));
        assert!(!contiguous_bytes(0, u128::MAX - 1));
    }
    #[test]
    fn wrap_and_sign_boundaries_are_disjoint() {
        assert_eq!(segments(255, 2, 8, false), [(255, 0), (0, 1)]);
        assert_eq!(segments(127, 2, 8, true), [(127, 0), (128, 1)]);
        for bits in [8, 16, 32, 64, 128] {
            let m = mask(bits);
            assert_eq!(segments(u128::MAX, 1, bits, false), [(m, 0), (0, 0)]);
            assert_eq!(signed_value(m, bits, true), -1);
            assert_eq!(segments(0, u128::MAX, bits, true), [(bias(bits, true), m)]);
            assert_eq!(segments(0, u128::MAX, bits, false), [(0, m)]);
        }
        assert_eq!(width("usize"), Some((64, false)));
        assert_eq!(width("isize"), Some((64, true)));
        assert_eq!(width("bool"), None);
    }
}
