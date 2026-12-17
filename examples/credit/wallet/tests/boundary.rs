use wallet::*;
#[test]
fn arithmetic() {
    for limit in [0, 1, 2, 3, 127, u32::MAX - 1, u32::MAX] {
        for n in [0, 1, 2, 3, 127, u32::MAX - 1, u32::MAX] {
            assert_eq!(amount::debit(limit, n).ok(), limit.checked_sub(n));
            let mut a = open(limit);
            let before = snapshot(&a);
            let r = post(&mut a, 0, n, 1);
            if n == 0 || n > limit {
                assert!(r.is_err());
                assert_eq!(snapshot(&a), before);
            } else {
                assert!(r.is_ok());
                assert_eq!(snapshot(&a), [limit, limit - 1, n - 1, 2]);
            }
            let mut b = open(limit);
            let result = top_up(&mut b, n);
            if let Some(sum) = limit.checked_add(n) {
                assert_eq!(result, Ok(()));
                assert_eq!(snapshot(&b), [sum, sum, 0, 1]);
            } else {
                assert_eq!(result, Err(5));
                assert_eq!(snapshot(&b), before);
            }
        }
    }
    assert_eq!(amount::advance(u32::MAX - 1, u32::MAX - 1), Ok(u32::MAX));
    assert_eq!(amount::advance(u32::MAX, u32::MAX), Err(5));
    assert_eq!(net(&[i64::MAX, 1]), None);
}
#[test]
fn replay_and_rollback() {
    let mut a = open(8);
    reserve(&mut a, 0, 7).unwrap();
    let before = snapshot(&a);
    assert_eq!(reserve(&mut a, 0, 7), Err(1));
    assert_eq!(commit(&mut a, 1, 8), Err(4));
    assert_eq!(snapshot(&a), before);
    commit(&mut a, 1, 2).unwrap();
    cancel(&mut a, 2).unwrap();
    assert_eq!(snapshot(&a), [8, 6, 0, 3]);
    let before = snapshot(&a);
    assert_eq!(cancel(&mut a, 2), Err(1));
    assert_eq!(post(&mut a, 3, 3, 4), Err(4));
    assert_eq!(snapshot(&a), before);
}
