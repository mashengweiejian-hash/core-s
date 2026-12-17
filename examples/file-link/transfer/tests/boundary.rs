use transfer::*;
#[test]
fn limits() {
    assert_eq!(frame_size(None), Err(4));
    assert_eq!(frame_size(Some(0)), Err(5));
    for i in 1..=255u8 {
        assert_eq!(frame_size(Some(i)), Ok(i));
    }
    assert_eq!(scan(&[], 0), Ok(()));
    for i in 0..=255u8 {
        assert_eq!(scan(&[1, i, 3], 3).is_err(), i == 0);
    }
    let mut s = new_session(255, 3);
    for n in 0..256 {
        let mut p = leases::fresh();
        let r = admit(
            &mut s,
            &mut p,
            leases::borrow_file(),
            leases::borrow_link(),
            b"abc",
            false,
        );
        assert_eq!(r.is_ok(), n < 255);
        assert_eq!([p.first, p.second, p.extra], [1, 2, 0]);
    }
    assert_eq!(s.progress.accepted, 255);
}
