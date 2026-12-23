//! Compute the mathematical result in i128, then partition by the Rust
//! bounds. Only the in-range edge can expose the raw sum as a Rust value.
use super::{arithmetic::Mode, *};

impl Machine<'_> {
    pub(super) fn dynamic(&mut self, a: &Num, b: &Num, sub: bool, mode: Mode, at: Span) -> Run {
        let Some(bounds @ (min, max)) = a.bounds.or(b.bounds) else {
            return unknown(at, "INTEGER_TYPE");
        };
        if a.bounds.is_some() && b.bounds.is_some() && a.bounds != b.bounds
            || a.low < min
            || a.high > max
            || b.low < min
            || b.high > max
        {
            return unknown(at, "INTEGER_WIDTH");
        }
        let (x, y) = self.points(a, b, at)?;
        let d = &mut self.s.domain;
        let (lo, hi) = if sub {
            d.range(x, y)
        } else {
            (a.low + b.low, a.high + b.high)
        };
        let key = super::difference::Operation {
            x,
            y,
            sub,
            mode,
            bounds,
        };
        let (name, z) = d
            .result(key, (lo, hi), self.program.rules.supports_v4())
            .map_err(domain_error(at))?;
        let zero = Point::constant(0);
        let (lo, hi) = d.range(z, zero);
        if mode == Mode::Plain && (lo < min || hi > max) {
            self.s.trace.push(format!(
                "{} {} {} in [{lo},{hi}] outside [{min},{max}]",
                a.label(),
                if sub { "-" } else { "+" },
                b.label()
            ));
            return self.panic_risk(at, "OVERFLOW");
        }
        let choices = [
            (0, lo.max(min), hi.min(max)),
            (-1, lo, hi.min(min - 1)),
            (1, lo.max(max + 1), hi),
        ];
        let feasible = choices
            .into_iter()
            .filter(|(_, l, h)| l <= h)
            .collect::<Vec<_>>();
        let (side, l, h) = feasible[self.choose(feasible.len())?];
        let d = &mut self.s.domain;
        d.restrict(z, zero, (l, h))
            .and_then(|_| d.close_sums())
            .map_err(domain_error(at))?;
        let (low, high) = d.range(z, zero);
        let raw = Num {
            low,
            high,
            bounds: Some(bounds),
            term: Some(Box::new(Term {
                key: name,
                offset: 0,
            })),
        };
        match (mode, side) {
            (Mode::Checked, 0) => Ok(Val::sum("Some", Val::Int(raw))),
            (Mode::Checked, _) => {
                self.s.trace.push("checked dynamic overflow".into());
                Ok(Val::sum("None", Val::Unit))
            }
            (_, 0) => Ok(Val::Int(raw)),
            (Mode::Saturating, _) => {
                let mut n = Num::constant(if side < 0 { min } else { max });
                n.bounds = Some(bounds);
                Ok(Val::Int(n))
            }
            (Mode::Wrapping, _) => {
                let shift = if side < 0 {
                    max - min + 1
                } else {
                    min - max - 1
                };
                let n = raw.translated(shift, bounds);
                if n.low < min || n.high > max {
                    return unknown(at, "INCONSISTENT_SHIFT");
                }
                Ok(Val::Int(n))
            }
            _ => unknown(at, "ARITHMETIC_UNPROVEN"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Partition {
        // 0, x, d, and the mathematical result, in intern order.
        ranges: [[(i128, i128); 4]; 4],
        output: Option<Num>,
    }
    impl Partition {
        fn contains(&self, inputs: [i128; 4]) -> bool {
            self.ranges.iter().enumerate().all(|(i, row)| {
                row.iter()
                    .enumerate()
                    .all(|(j, &(lo, hi))| (lo..=hi).contains(&(inputs[i] - inputs[j])))
            })
        }
    }
    fn split(ty: &str, op: &str, rules: Rules) -> Vec<Partition> {
        let program = Index {
            rules,
            ..Index::default()
        };
        let mut paths = vec![vec![]];
        let mut partitions = vec![];
        while let Some(choices) = paths.pop() {
            let mut m = Machine {
                program: &program,
                s: Frame {
                    choices,
                    ..Frame::default()
                },
            };
            let x = Num::named(ty, "x").unwrap();
            let d = Num::named(ty, "d").unwrap();
            let output = match m.safe_op(x, d, op, Span::call_site()) {
                Err(Signal::Fork(n)) => {
                    for i in 0..n {
                        let mut next = m.s.choices.clone();
                        next.push(i);
                        paths.push(next);
                    }
                    continue;
                }
                Ok(Val::Sum("None", _)) => None,
                Ok(Val::Sum("Some", v)) => match *v {
                    Val::Int(n) => Some(n),
                    _ => panic!(),
                },
                Ok(Val::Int(n)) => Some(n),
                _ => panic!("unmodeled {ty} {op}"),
            };
            if rules.supports_v4() {
                let again = m.safe_op(
                    Num::named(ty, "x").unwrap(),
                    Num::named(ty, "d").unwrap(),
                    op,
                    Span::call_site(),
                );
                let second = match again {
                    Ok(Val::Sum("None", _)) => None,
                    Ok(Val::Sum("Some", v)) => {
                        if let Val::Int(n) = *v {
                            Some(n)
                        } else {
                            panic!()
                        }
                    }
                    Ok(Val::Int(n)) => Some(n),
                    _ => panic!("repeat repartitioned"),
                };
                assert_eq!(output, second);
                assert_eq!(m.s.domain.relation_count(), 1);
            }
            let p = |index| Point { index, offset: 0 };
            let ranges =
                std::array::from_fn(|i| std::array::from_fn(|j| m.s.domain.range(p(i), p(j))));
            partitions.push(Partition { ranges, output });
        }
        partitions
    }

    #[test]
    fn dynamic_paths_cover_every_i8_and_u8_pair_once() {
        verify(Rules::V03);
    }
    #[test]
    fn repeated_dynamic_paths_against_wide_oracle() {
        verify(Rules::V04);
        verify(Rules::V05);
    }
    fn verify(rules: Rules) {
        let mut count = 0;
        macro_rules! compare {
            ($ty:ty,$op:ident,$sub:expr,$to_option:expr) => {
                let parts = split(stringify!($ty), stringify!($op), rules);
                for x in <$ty>::MIN..=<$ty>::MAX {
                    for d in <$ty>::MIN..=<$ty>::MAX {
                        let (a, b) = (i128::from(x), i128::from(d));
                        let raw = if $sub { a - b } else { a + b };
                        let mut hits = parts.iter().filter(|p| p.contains([0, a, b, raw]));
                        let part = hits.next().expect("missing concrete branch");
                        assert!(hits.next().is_none());
                        let actual = part.output.as_ref().map(|n| {
                            let v = if let Some(t) = &n.term {
                                assert_eq!(t.key, if $sub { "@1:difference" } else { "@1:sum" });
                                raw + t.offset
                            } else {
                                assert!(n.exact());
                                n.low
                            };
                            assert!((n.low..=n.high).contains(&v));
                            v
                        });
                        let truth: Option<$ty> = ($to_option)(x.$op(d));
                        assert_eq!(actual, truth.map(i128::from));
                        count += 1;
                    }
                }
            };
        }
        macro_rules! all {
            ($ty:ty) => {
                compare!($ty, checked_add, false, std::convert::identity);
                compare!($ty, checked_sub, true, std::convert::identity);
                compare!($ty, wrapping_add, false, Some);
                compare!($ty, wrapping_sub, true, Some);
                compare!($ty, saturating_add, false, Some);
                compare!($ty, saturating_sub, true, Some);
            };
        }
        all!(i8);
        all!(u8);
        assert_eq!(count, 786432);
    }

    #[test]
    fn repeated_and_distinct_relations_have_separate_budgets() {
        let index = Index {
            rules: Rules::V04,
            ..Index::default()
        };
        let mut m = Machine {
            program: &index,
            s: Frame::default(),
        };
        let mut x = Num::named("u8", "x").unwrap();
        let mut y = Num::named("u8", "y").unwrap();
        x.high = 2;
        y.high = 2;
        for n in 1..=256 {
            assert!(m
                .dynamic(&x, &y, false, Mode::Plain, Span::call_site())
                .is_ok());
            if [24, 25, 29, 64, 256].contains(&n) {
                assert_eq!(m.s.domain.relation_count(), 1);
            }
        }
        for k in 1..=24 {
            let shifted = x.translated(k, (0, 255));
            let actual = m.dynamic(&shifted, &y, false, Mode::Plain, Span::call_site());
            if k == 24 {
                assert!(matches!(
                    actual,
                    Err(Signal::Stop("UNKNOWN", "DYNAMIC_LIMIT", _))
                ))
            } else {
                assert!(actual.is_ok());
            }
        }
        assert_eq!(m.s.domain.relation_count(), 24);
    }
    #[test]
    fn ordered_operands_modes_and_versions_are_distinct() {
        let index = Index {
            rules: Rules::V04,
            ..Index::default()
        };
        let mut m = Machine {
            program: &index,
            s: Frame::default(),
        };
        let mut a = Num::named("u8", "a").unwrap();
        let mut b = Num::named("u8", "b").unwrap();
        a.low = 4;
        a.high = 7;
        b.high = 2;
        let at = Span::call_site();
        for mode in [Mode::Plain, Mode::Checked, Mode::Wrapping, Mode::Saturating] {
            assert!(m.dynamic(&a, &b, false, mode, at).is_ok());
        }
        assert!(m.dynamic(&b, &a, false, Mode::Plain, at).is_ok());
        assert!(m.dynamic(&a, &b, true, Mode::Plain, at).is_ok());
        let Ok(version) = m.version(a.clone(), "new", at) else {
            panic!()
        };
        assert!(m.dynamic(&version, &b, false, Mode::Plain, at).is_ok());
        m.s.domain.forget_operations();
        assert!(m.dynamic(&version, &b, false, Mode::Plain, at).is_ok());
        assert_eq!(m.s.domain.relation_count(), 8);
    }
}
