// Independent streaming scan. No window iterator or production predicate.
fn scan(bytes: &[u8]) -> bool {
    let mut previous_cr = false;
    for &byte in bytes {
        if previous_cr && byte == 10 {
            return true;
        }
        previous_cr = byte == 13;
    }
    false
}

#[test]
fn reference() {
    for (input, expected) in [
        (&b""[..], false),
        (b"\r", false),
        (b"\n", false),
        (b"\r\n", true),
        (b"\r\nX", true),
        (b"X\r\n", true),
        (b"\r\n\r\n", true),
        (b"\r\r\n", true),
        (b"\rX\n", false),
        (b"\xff\n\r", false),
    ] {
        assert_eq!(scan(input), expected);
        assert_eq!(transfer::has_separator(input), expected);
    }
    let mut count = 0;
    for len in 0..=8 {
        let mut data = vec![0; len];
        for mut bits in 0..(1 << (2 * len)) {
            for byte in &mut data {
                *byte = [0, 10, 13, 255][bits & 3];
                bits >>= 2;
            }
            assert_eq!(transfer::has_separator(&data), scan(&data), "{data:?}");
            count += 1;
        }
    }
    assert_eq!(count, 87381);
    println!("separator reference: 10 named + {count} generated");
}
