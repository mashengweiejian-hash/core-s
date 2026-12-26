use super::*;

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(in crate::walk) enum Mode {
    Plain,
    Checked,
    Saturating,
    Wrapping,
}
fn interval(low: i128, high: i128, bounds: (i128, i128)) -> Num {
    Num {
        low,
        high,
        term: None,
        bounds: Some(bounds),
    }
}
fn width_ok(x: &Num) -> bool {
    x.low >= i64::MIN as i128 && x.high <= u64::MAX as i128
}

impl Machine<'_> {
    // delta is a mathematical integer. Interpret it as Rust arithmetic only
    // after the lower/upper guard for this specific path has been resolved.
    fn shift(
        &mut self,
        base: &Num,
        delta: i128,
        bounds: (i128, i128),
        mode: Mode,
        at: Span,
    ) -> Run {
        let (min, max) = bounds;
        let base = base.narrowed(&self.s);
        let outside = if base.low + delta >= min && base.high + delta <= max {
            false
        } else if mode == Mode::Plain {
            if !base.symbolic() {
                return unknown(at, "ARITHMETIC_UNPROVEN");
            }
            self.s.trace.push(format!(
                "{} in [{},{}] offset {delta:+} outside [{min},{max}]",
                base.label(),
                base.low,
                base.high
            ));
            return self.panic_risk(at, "OVERFLOW");
        } else {
            let (cut, bad) = if delta > 0 {
                (max - delta, Greater)
            } else {
                (min - delta, Less)
            };
            self.compare(&base, &Num::constant(cut), at)? == bad
        };
        let base = base.narrowed(&self.s);
        let value = match (outside, mode) {
            (false, _) => base.translated(delta, bounds),
            (true, Mode::Checked) => {
                self.s
                    .trace
                    .push(format!("checked overflow {} {delta:+}", base.label()));
                return Ok(Val::sum("None", Val::Unit));
            }
            (true, Mode::Saturating) => {
                let cap = if delta > 0 { max } else { min };
                self.s
                    .trace
                    .push(format!("saturate {} -> {cap}", base.label()));
                interval(cap, cap, bounds)
            }
            (true, Mode::Wrapping) => {
                let width = max - min + 1;
                let actual = if delta > 0 {
                    delta - width
                } else {
                    delta + width
                };
                self.s.trace.push(format!(
                    "wrap {} {delta:+} effective {actual:+}",
                    base.label()
                ));
                base.translated(actual, bounds)
            }
            (true, Mode::Plain) => return unknown(at, "ARITHMETIC_UNPROVEN"),
        };
        if value.low < min || value.high > max || value.low > value.high {
            return unknown(at, "INCONSISTENT_SHIFT");
        }
        if mode == Mode::Checked {
            Ok(Val::sum("Some", Val::Int(value)))
        } else {
            Ok(Val::Int(value))
        }
    }

    pub(in crate::walk) fn integer(&mut self, a: &Num, b: &Num, op: &BinOp, at: Span) -> Run {
        let a = a.narrowed(&self.s);
        let b = b.narrowed(&self.s);
        if !width_ok(&a) || !width_ok(&b) {
            return unknown(at, "INTEGER_WIDTH");
        }
        if self.program.rules == Rules::V06 {
            match op {
                BinOp::Shl(_) | BinOp::Shr(_) => {
                    return self.bit_shift(&a, &b, matches!(op, BinOp::Shl(_)), at)
                }
                BinOp::BitAnd(_) | BinOp::BitOr(_) | BinOp::BitXor(_) => {
                    return self.bit_operation(&a, &b, op, at)
                }
                _ => {}
            }
        }
        let Some(bounds @ (min, max)) = a.bounds.or(b.bounds) else {
            return unknown(at, "UNTYPED_ARITHMETIC");
        };
        if b.exact() && matches!(op, BinOp::Add(_) | BinOp::Sub(_)) {
            let delta = if matches!(op, BinOp::Add(_)) {
                b.low
            } else {
                -b.low
            };
            return self.shift(&a, delta, bounds, Mode::Plain, at);
        }
        if a.exact() && matches!(op, BinOp::Add(_)) {
            return self.shift(&b, a.low, bounds, Mode::Plain, at);
        }
        if self.program.rules.supports_v3()
            && a.symbolic()
            && b.symbolic()
            && matches!(op, BinOp::Add(_) | BinOp::Sub(_))
        {
            return self.dynamic(&a, &b, matches!(op, BinOp::Sub(_)), Mode::Plain, at);
        }
        let (low, high) = match op {
            BinOp::Sub(_) if a.symbolic() && b.symbolic() => {
                let (x, y) = self.points(&a, &b, at)?;
                let (lo, hi) = self.s.domain.range(x, y);
                if lo < min || hi > max {
                    return self.panic_risk(at, "OVERFLOW");
                }
                (lo, hi)
            }
            BinOp::Add(_) => (a.low + b.low, a.high + b.high),
            BinOp::Sub(_) => (a.low - b.high, a.high - b.low),
            BinOp::Mul(_) => {
                let mut lo = i128::MAX;
                let mut hi = i128::MIN;
                for x in [a.low, a.high] {
                    for y in [b.low, b.high] {
                        let Some(z) = x.checked_mul(y) else {
                            return unknown(at, "PRODUCT_WIDTH");
                        };
                        lo = lo.min(z);
                        hi = hi.max(z);
                    }
                }
                (lo, hi)
            }
            BinOp::Div(_) | BinOp::Rem(_) => {
                if b.low <= 0 && b.high >= 0 {
                    if b.symbolic() {
                        return self.panic_risk(at, "DIVIDE_BY_ZERO");
                    }
                    return unknown(at, "DIVISOR_RANGE");
                }
                if min < 0 && a.low == min && b.low <= -1 && b.high >= -1 {
                    if !a.symbolic() || !b.symbolic() {
                        return unknown(at, "SIGNED_DIV_RANGE");
                    }
                    let (x, y) = self.points(&a, &b, at)?;
                    let mut witness = self.s.domain.clone();
                    if witness.assume(x, Point::constant(min), Equal).is_ok()
                        && witness.assume(y, Point::constant(-1), Equal).is_ok()
                    {
                        return self.panic_risk(at, "SIGNED_DIV_OVERFLOW");
                    }
                }
                (min, max)
            }
            BinOp::BitAnd(_) | BinOp::BitOr(_) | BinOp::BitXor(_) => (min, max),
            _ => return unknown(at, "UNMODELED_ARITHMETIC"),
        };
        if low < min || high > max {
            // A rectangular interval alone does not witness a violation. Only
            // diagnose an extremum if the operands can attain it together.
            if a.symbolic() && b.symbolic() {
                let (x, y) = self.points(&a, &b, at)?;
                for left in [a.low, a.high] {
                    for right in [b.low, b.high] {
                        let z = match op {
                            BinOp::Add(_) => left + right,
                            BinOp::Sub(_) => left - right,
                            _ => left * right,
                        };
                        if !(min..=max).contains(&z) {
                            let mut witness = self.s.domain.clone();
                            if witness.assume(x, Point::constant(left), Equal).is_ok()
                                && witness.assume(y, Point::constant(right), Equal).is_ok()
                            {
                                return self.panic_risk(at, "OVERFLOW");
                            }
                        }
                    }
                }
            }
            return unknown(at, "ARITHMETIC_UNPROVEN");
        }
        Ok(Val::Int(interval(low, high, bounds)))
    }

    pub(in crate::walk) fn safe_op(&mut self, n: Num, b: Num, name: &str, at: Span) -> Run {
        let n = n.narrowed(&self.s);
        let b = b.narrowed(&self.s);
        let Some(bounds @ (min, max)) = n.bounds else {
            return unknown(at, "INTEGER_TYPE");
        };
        if !width_ok(&b) || b.low < min || b.high > max {
            return unknown(at, "INTEGER_WIDTH");
        }
        let (mode, sub) = match name {
            "checked_add" => (Mode::Checked, false),
            "checked_sub" => (Mode::Checked, true),
            "saturating_add" => (Mode::Saturating, false),
            "saturating_sub" => (Mode::Saturating, true),
            "wrapping_add" => (Mode::Wrapping, false),
            "wrapping_sub" => (Mode::Wrapping, true),
            "saturating_mul" | "wrapping_mul" => return Ok(Val::Int(interval(min, max, bounds))),
            _ => return unknown(at, "UNSUPPORTED_EXPRESSION"),
        };
        if b.exact() {
            return self.shift(&n, if sub { -b.low } else { b.low }, bounds, mode, at);
        }
        if !sub && n.exact() {
            return self.shift(&b, n.low, bounds, mode, at);
        }
        if self.program.rules.supports_v3() {
            return self.dynamic(&n, &b, sub, mode, at);
        }
        if mode == Mode::Checked {
            return unknown(at, "NON_CONSTANT_OFFSET");
        }
        Ok(Val::Int(interval(min, max, bounds)))
    }
}
