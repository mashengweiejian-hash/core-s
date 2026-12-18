// Stop at the first invalid prefix. A valid previous prefix plus one i64
// always fits in i128, irrespective of the length of the original slice.
fn wide(entries: &[i64]) -> Option<i64> {
    let mut sum = 0i128;
    for &value in entries {
        sum += i128::from(value);
        if !(i128::from(i64::MIN)..=i128::from(i64::MAX)).contains(&sum) {
            return None;
        }
    }
    Some(i64::try_from(sum).unwrap())
}

#[test]
fn reference() {
    const LO: i64 = i64::MIN;
    const HI: i64 = i64::MAX;
    for (input, expected) in [
        (&[][..], Some(0)),
        (&[-2, -1], Some(-3)),
        (&[LO], Some(LO)),
        (&[HI], Some(HI)),
        (&[LO, HI], Some(-1)),
        (&[HI, 1, -1], None),
        (&[LO, -1, 1], None),
        (&[HI, -1, 1], Some(HI)),
        (&[LO, 1, -1], Some(LO)),
    ] {
        assert_eq!(wide(input), expected);
        assert_eq!(wallet::net(input), expected);
    }
    let values = [LO, LO + 1, -1, 0, 1, HI - 1, HI];
    let mut count = 0;
    let mut failures = 0;
    for len in 0..=6 {
        let mut data = vec![0; len];
        for mut code in 0..values.len().pow(len as u32) {
            for element in &mut data {
                *element = values[code % values.len()];
                code /= values.len();
            }
            let expected = wide(&data);
            assert_eq!(wallet::net(&data), expected, "{data:?}");
            count += 1;
            failures += usize::from(expected.is_none());
        }
    }
    assert_eq!(count, 137257);
    let mut late = vec![0; 65536];
    late.extend([HI, 1, -1]);
    assert_eq!(wallet::net(&late), wide(&late));
    assert_eq!(wide(&late), None);
    println!("net reference: 9 named + {count} generated ({failures} overflow) + late");
}
