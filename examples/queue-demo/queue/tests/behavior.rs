use queue::{
    dispatch::apply,
    history::{events, snapshot},
    state::new,
};

#[test]
fn stale_cancel_returns_only_the_guard_and_preserves_every_field() {
    let mut q = new();
    assert_eq!(events(&apply(&mut q, "claim", 0, 2)), [0, 0, 11]);
    let before = snapshot(&q);
    let err = apply(&mut q, "cancel", 1, 0);
    assert_eq!(err.code, 2);
    assert_eq!(events(&err), [0, 13, 23]);
    assert_eq!(before, snapshot(&q));
    assert_eq!(events(&apply(&mut q, "cancel", 1, 1)), [13, 23, 21]);
    assert_eq!(events(&apply(&mut q, "cancel", 1, 1)), [0, 13, 23]);
    assert_eq!(snapshot(&q), [1, 3, 1, 2, 2, 0, 0, 0, 0]);
}
#[test]
fn repeated_ack_is_rejected_without_a_second_refund() {
    let mut q = new();
    apply(&mut q, "claim", 0, 2);
    assert_eq!(events(&apply(&mut q, "ack", 1, 1)), [0, 0, 21]);
    let before = snapshot(&q);
    let repeat = apply(&mut q, "ack", 1, 1);
    assert_eq!(repeat.code, 1);
    assert_eq!(events(&repeat), [0; 3]);
    assert_eq!(snapshot(&q), before);
}
#[test]
fn saturation_expiry_and_next_job() {
    let mut q = new();
    apply(&mut q, "claim", 0, 2);
    let before = snapshot(&q);
    assert_eq!(apply(&mut q, "claim", 0, 1).code, 3);
    assert_eq!(apply(&mut q, "expire", 1, 1).code, 4);
    assert_eq!(snapshot(&q), before);
    assert_eq!(events(&apply(&mut q, "expire", 1, 2)), [0, 0, 21]);
    assert_eq!(events(&apply(&mut q, "claim", 0, 1)), [0, 0, 12]);
    assert_eq!(apply(&mut q, "ack", 2, 1).code, 2);
    assert_eq!(events(&apply(&mut q, "ack", 2, 2)), [0, 0, 22]);
    assert_eq!(snapshot(&q), [1, 3, 1, 2, 2, 2, 2, 1, 0]);
}
