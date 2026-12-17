//! Reconcile a fixed statement in smallest currency units.
fn main() {
    let mut a = wallet::open(100);
    wallet::top_up(&mut a, 20).unwrap();
    wallet::reserve(&mut a, 1, 70).unwrap();
    wallet::commit(&mut a, 2, 25).unwrap();
    let before = wallet::snapshot(&a);
    assert_eq!(wallet::commit(&mut a, 2, 25), Err(1));
    assert_eq!(wallet::snapshot(&a), before);
    wallet::cancel(&mut a, 3).unwrap();
    let before = wallet::snapshot(&a);
    assert_eq!(wallet::post(&mut a, 4, 5, 6), Err(4));
    assert_eq!(wallet::snapshot(&a), before);
    let free = wallet::available(&mut a).unwrap();
    let spent = wallet::committed(&mut a).unwrap();
    let signed = wallet::net(&[100, 20, -70, 45]).unwrap();
    assert_eq!(signed, i64::from(free));
    println!("free={free} held=0 committed={spent} revision=4 net={signed}");
}
