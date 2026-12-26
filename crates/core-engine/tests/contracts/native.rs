//! Rust witnesses use the observed capacity, never an assumed growth factor.
//! Test setup and observations are outside the contracted body.
use super::*;

fn witness(id: &str) -> &'static str {
    match id {
        "capacity/enqueue" => {
            r#"
            for min in [0, 1, 4] {
                let mut dst = Buffer { bytes: Vec::with_capacity(min) };
                let capacity = dst.bytes.capacity();
                for n in [0, capacity.saturating_sub(1), capacity] {
                    dst.bytes.resize(n, 0);
                    for byte in [7, 9] {
                        let before = dst.bytes.len();
                        let accepted = enqueue(&mut dst, byte);
                        assert_eq!(accepted, before < capacity);
                        assert_eq!(dst.bytes.len(), before + usize::from(accepted));
                        assert_eq!(dst.bytes.capacity(), capacity);
                        if accepted { assert_eq!(dst.bytes[before], byte); }
                    }
                }
            }
        "#
        }
        "capacity/unguarded" => {
            r#"
            let mut dst = Buffer { bytes: Vec::new() };
            assert_eq!(dst.bytes.capacity(), 0);
            assert!(enqueue(&mut dst, 7));
            assert_eq!(dst.bytes, [7]);
            assert!(dst.bytes.capacity() > 0);
        "#
        }
        "capacity/dynamic-helper" | "capacity/dynamic-root" => {
            r#"
            let mut dst = Buffer { bytes: Vec::new() };
            assert!(!enqueue(&mut dst, 7));
            let mut v = Vec::new();
            independent(&mut v);
            assert_eq!(v, [9]);
            assert!(v.capacity() > 0);
        "#
        }
        "capacity/zero-sized" => {
            r#"
            let mut v = Vec::new();
            run(&mut v);
            assert_eq!(v.len(), 1);
            assert_eq!(v.capacity(), usize::MAX);
        "#
        }
        "capacity/namesake" => {
            r#"
            let panic = std::panic::catch_unwind(|| run(&mut Vec)).unwrap_err();
            assert_eq!(panic.downcast_ref::<&str>(), Some(&"namesake"));
        "#
        }
        "capacity/pop" => {
            r#"
            for mut v in [vec![], vec![1], vec![1, 2, 3]] {
                let (before, cap) = (v.len(), v.capacity());
                run(&mut v, 11);
                assert_eq!(v.capacity(), cap);
                assert_eq!(v.len(), before);
                if before > 0 { assert_eq!(v.last(), Some(&11)); }
            }
        "#
        }
        "capacity/slice" => {
            r#"
            run(&Vec::new());
            run(&vec![7]);
        "#
        }
        "utf8/enough" => {
            r#"
            for spare in 0..=3 {
                let mut s = String::with_capacity(4);
                let cap = s.capacity();
                s.push_str(&"a".repeat(cap - spare));
                let old = s.len();
                run(&mut s);
                assert_eq!(&s[old..], if spare >= 2 { "é" } else { "" });
                assert_eq!(s.capacity(), cap);
            }
        "#
        }
        "utf8/one-short" => {
            r#"
            let mut s = String::with_capacity(1);
            let cap = s.capacity();
            s.push_str(&"a".repeat(cap - 1));
            assert_eq!(s.capacity() - s.len(), 1);
            run(&mut s);
            assert!(s.ends_with('é'));
            assert_eq!(s.len(), cap + 1);
            assert!(s.capacity() > cap);
        "#
        }
        "utf8/char" => {
            r#"
            for ch in ['z', 'é', '界', '🦀'] {
                for spare in [3, 4] {
                    let mut s = String::with_capacity(4);
                    let cap = s.capacity();
                    s.push_str(&"x".repeat(cap - spare));
                    let old = s.len();
                    run(&mut s, ch);
                    assert_eq!(s.capacity(), cap);
                    assert_eq!(s.len() - old, if spare == 4 { ch.len_utf8() } else { 0 });
                }
            }
        "#
        }
        "utf8/boundary" => {
            r#"
            run(&String::new());
            run(&String::from("a"));
            assert!(std::panic::catch_unwind(|| run(&String::from("é"))).is_err());
        "#
        }
        "elements/clear" => {
            r#"
            let mut v = vec![Box::new("a".to_owned()), Box::new("界".to_owned())];
            let cap = v.capacity();
            run(&mut v);
            assert_eq!(v.len(), 0);
            assert_eq!(v.capacity(), cap);
            run(&mut v);
        "#
        }
        "elements/box-read" => {
            r#"
            for x in 0..=u8::MAX { assert_eq!(run(Box::new(x)), x); }
        "#
        }
        "elements/box-panic" => {
            r#"
            let cause = std::panic::catch_unwind(|| run(Box::new(Fuse { byte: 1 }))).unwrap_err();
            assert_eq!(cause.downcast_ref::<&str>(), Some(&"fuse"));
        "#
        }
        "elements/opaque" => {
            r#"
            run(Batch { files: Vec::new() });
        "#
        }
        "aliases/rechecked" => {
            r#"
            for spare in 0..=3 {
                let mut v = Vec::with_capacity(4);
                let cap = v.capacity();
                v.resize(cap - spare, 0);
                let old = v.len();
                run(&mut v);
                assert_eq!(&v[old..], &[7, 9][..spare.min(2)]);
                assert_eq!(v.capacity(), cap);
            }
        "#
        }
        "aliases/stale-capacity" => {
            r#"
            let mut v = Vec::with_capacity(1);
            let cap = v.capacity();
            v.resize(cap - 1, 0);
            run(&mut v);
            assert_eq!(&v[cap-1..], &[7, 9]);
            assert!(v.capacity() > cap);
        "#
        }
        "aliases/stale-length" => {
            r#"
            run(&mut Vec::new());
            assert!(std::panic::catch_unwind(|| run(&mut vec![1])).is_err());
        "#
        }
        "aliases/escape" => {
            r#"
            let mut v = vec![12];
            run(&mut v);
            assert_eq!(v, [12]);
        "#
        }
        _ => panic!("missing native witness for {id}"),
    }
}

fn strip(src: &str) -> String {
    let marker = "#[core_contracts::contract(";
    assert_eq!(src.matches(marker).count(), 1);
    src.lines()
        .filter(|line| !line.starts_with(marker))
        .collect::<Vec<_>>()
        .join("\n")
}

#[test]
fn native_container_witnesses() {
    let copy = CopyDir::new("native-containers");
    let suite = Suite::read(&copy.0);
    let mut src = String::new();
    let mut count = 0;
    for id in &suite.cases {
        if !CONTAINERS.contains(&id.split_once('/').unwrap().0) {
            continue;
        }
        let name = id.replace(['/', '-'], "_");
        let original = strip(&input(&copy.0, id));
        let check = witness(id);
        let extra = if id.starts_with("capacity/dynamic-") {
            strip(EXTRA)
        } else {
            String::new()
        };
        src.push_str(&format!(
            "mod {name} {{\n{original}\n{extra}\n#[test] fn witness() {{ {check} }}\n}}\n"
        ));
        count += 1;
    }
    assert!(count >= 12);
    let mixed = strip(&branched(&copy.0));
    src.push_str(&format!(
        "mod branched {{\n{mixed}\n #[test] fn paths() {{
            let mut dst = Buffer {{ bytes: Vec::new() }};
            enqueue(&mut dst, 7, true);
            assert_eq!(dst.bytes.capacity(), 0);
            enqueue(&mut dst, 9, false);
            assert!(dst.bytes.capacity() > 0);
            assert_eq!(dst.bytes, [9]);
        }} }}\n"
    ));
    let safe = strip(&input(&copy.0, "elements/box-panic")).replace("panic!(\"fuse\");", "");
    src.push_str(&format!(
        "mod harmless {{\n{safe}\n #[test] fn witness() {{ run(Box::new(Fuse {{ byte: 1 }})); }} }}\n"
    ));
    run_native(&copy.0, "containers", src);
}
