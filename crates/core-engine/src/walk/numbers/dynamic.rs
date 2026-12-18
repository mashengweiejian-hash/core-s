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
        let name = d.fresh(if sub { "difference" } else { "sum" });
        let z = Point {
            index: d.intern(&name, lo, hi).map_err(domain_error(at))?,
            offset: 0,
        };
        // In subtraction x-y=z amounts to z+y=x, including negative y.
        if sub { d.sum(z, y, x) } else { d.sum(x, y, z) }.map_err(domain_error(at))?;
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
    fn split(ty: &str, op: &str) -> Vec<Partition> {
        let program = Index {
            rules: Rules::V03,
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
            let p = |index| Point { index, offset: 0 };
            let ranges =
                std::array::from_fn(|i| std::array::from_fn(|j| m.s.domain.range(p(i), p(j))));
            partitions.push(Partition { ranges, output });
        }
        partitions
    }

    #[test]
    fn dynamic_paths_cover_every_i8_and_u8_pair_once() {
        let mut count = 0;
        macro_rules! compare {
            ($ty:ty,$op:ident,$sub:expr,$to_option:expr) => {
                let parts = split(stringify!($ty), stringify!($op));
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
}
