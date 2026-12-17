use super::*;

fn interpret(index: &Index, kind: &str, op: &str, k: i128) -> Vec<Option<i128>> {
    let base = Num::named(kind, "n").unwrap();
    let mut slots = vec![None; 256];
    let mut paths = vec![vec![]];
    while let Some(choices) = paths.pop() {
        let mut m = Machine {
            program: index,
            s: Frame {
                choices,
                ..Frame::default()
            },
        };
        let value = match m.safe_op(base.clone(), Num::constant(k), op, Span::call_site()) {
            Err(Signal::Fork(ways)) => {
                for i in 0..ways {
                    let mut v = m.s.choices.clone();
                    v.push(i);
                    paths.push(v);
                }
                continue;
            }
            Ok(Val::Sum("None", _)) => None,
            Ok(Val::Sum("Some", payload)) => match *payload {
                Val::Int(n) => Some(n),
                _ => panic!(),
            },
            Ok(Val::Int(n)) => Some(n),
            _ => panic!("unexpected status: {op} {k}"),
        };
        let covered = base.narrowed(&m.s);
        for x in covered.low..=covered.high {
            let slot = &mut slots[(x - base.low) as usize];
            assert!(slot.is_none(), "overlapping branches");
            *slot = Some(value.as_ref().map(|v| {
                let result = match &v.term {
                    Some(t) => {
                        assert_eq!(t.key, "n");
                        x + t.offset
                    }
                    None => {
                        assert!(v.exact());
                        v.low
                    }
                };
                assert!((v.low..=v.high).contains(&result));
                result
            }));
        }
    }
    slots
        .into_iter()
        .map(|p| p.expect("uncovered value"))
        .collect()
}

#[test]
fn all_byte_shifts_against_rust() {
    let index = Index::default();
    let mut checks = 0;
    macro_rules! verify {
        ($ty:ty) => {
            for k in <$ty>::MIN..=<$ty>::MAX {
                for op in [
                    "checked_add",
                    "checked_sub",
                    "saturating_add",
                    "saturating_sub",
                    "wrapping_add",
                    "wrapping_sub",
                ] {
                    let values = interpret(&index, stringify!($ty), op, i128::from(k));
                    for (x, got) in (<$ty>::MIN..=<$ty>::MAX).zip(values) {
                        let expected = match op {
                            "checked_add" => x.checked_add(k),
                            "checked_sub" => x.checked_sub(k),
                            "saturating_add" => Some(x.saturating_add(k)),
                            "saturating_sub" => Some(x.saturating_sub(k)),
                            "wrapping_add" => Some(x.wrapping_add(k)),
                            "wrapping_sub" => Some(x.wrapping_sub(k)),
                            _ => unreachable!(),
                        };
                        assert_eq!(got, expected.map(i128::from), "{x} {op} {k}");
                        checks += 1;
                    }
                }
            }
        };
    }
    verify!(i8);
    verify!(u8);
    assert_eq!(checks, 786_432);
}

#[test]
fn difference_closure_exactly_matches_small_models() {
    let mut base = Domain::default();
    let mut point = |name| Point {
        index: base.intern(name, -3, 3).unwrap(),
        offset: 0,
    };
    let x = point("x");
    let y = point("y");
    let z = point("z");
    for a in -4..=4 {
        for b in -4..=4 {
            for o1 in [Less, Equal, Greater] {
                for o2 in [Less, Equal, Greater] {
                    let mut d = base.clone();
                    let consistent = d
                        .assume(Point { offset: a, ..x }, y, o1)
                        .and_then(|()| d.assume(Point { offset: b, ..y }, z, o2))
                        .is_ok();
                    let mut differences = vec![];
                    for i in -3..=3 {
                        for j in -3..=3 {
                            for k in -3..=3 {
                                if (i + a).cmp(&j) == o1 && (j + b).cmp(&k) == o2 {
                                    differences.push(i - k)
                                }
                            }
                        }
                    }
                    assert_eq!(consistent, !differences.is_empty());
                    if consistent {
                        assert_eq!(
                            d.range(x, z),
                            (
                                *differences.iter().min().unwrap(),
                                *differences.iter().max().unwrap()
                            )
                        );
                        for shift in -5..=5 {
                            for order in [Less, Equal, Greater] {
                                assert_eq!(
                                    d.possible(Point { offset: shift, ..x }, z, order),
                                    differences.iter().any(|v| (v + shift).cmp(&0) == order)
                                );
                            }
                        }
                    }
                }
            }
        }
    }
}

#[test]
fn writes_do_not_retarget_saved_values() {
    let index = Index::default();
    let base = Num::named("u16", "source").unwrap();
    let shifted = base.translated(5, (0, 65535));
    let mut m = Machine {
        program: &index,
        s: Frame::default(),
    };
    m.s.locals.push(("source".into(), Val::Int(base.clone())));
    let ptr = base.point(&mut m.s.domain).unwrap();
    m.s.domain.assume(ptr, Point::constant(30), Less).unwrap();
    m.write_number(0, Num::constant(50), Span::call_site())
        .ok()
        .unwrap();
    let Val::Int(updated) = m.s.locals[0].1.clone() else {
        panic!()
    };
    assert_eq!(
        m.compare(&updated, &shifted, Span::call_site()).ok(),
        Some(Greater)
    );
    assert_eq!(
        m.compare(&base, &shifted, Span::call_site()).ok(),
        Some(Less)
    );
    assert_eq!(shifted.narrowed(&m.s).high, 34);
}

#[test]
fn limit_cannot_fall_back_to_pass() {
    let mut d = Domain::default();
    for i in 0..48 {
        d.intern(&i.to_string(), 0, 255).unwrap();
    }
    assert_eq!(d.intern("excess", 0, 255), Err("DIFFERENCE_LIMIT"));
}
