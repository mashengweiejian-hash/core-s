//! All inputs compile without the SDK markers. Separate probes record effects
//! of dropping a captured ticket, the first allocation and cursor positions.
use super::*;

fn strip(src: &str) -> String {
    src.lines()
        .filter(|line| !line.trim_start().starts_with("#[core_contracts::contract("))
        .collect::<Vec<_>>()
        .join("\n")
}

fn witness(id: &str) -> &'static str {
    match id {
        "lazy/deferred" => "run(&[]); run(&[1]); run(&[1, 2, 3]);",
        "lazy/consumed" => {
            r#"
            run(&[]);
            super::panics("mapped", || run(&[9]));
            super::panics("mapped", || run(&[1, 2]));
        "#
        }
        "lazy/capture-drop" => {
            r#"
            super::panics("guard", || run(&[]));
            super::panics("guard", || run(&[1, 2]));
        "#
        }
        "lazy/mutable" => {
            r#"
            assert_eq!(run(&[]), 0);
            assert_eq!(run(&[1]), 1);
            assert_eq!(run(&[3, 2, 1]), 1);
            assert_eq!(run(&[3, 0, 7]), 0);
        "#
        }
        "lazy/resource" => {
            r#"
            run(Ticket { state: State::Open }, &[]);
            run(Ticket { state: State::Open }, &[1, 2]);
        "#
        }
        "search/any" | "search/find" => {
            r#"
            assert!(!run(&[], 7));
            assert!(run(&[7], 7));
            assert!(run(&[0, 1, 7, 9], 7));
            assert!(!run(&[1, 2, 3], 7));
            assert!(run(&[3; 4096], 3));
        "#
        }
        "search/predicate" => {
            r#"
            assert!(!run(&[]));
            assert!(run(&[4]));
            assert!(run(&[8, 7]));
        "#
        }
        "search/filter" => {
            r#"
            assert!(!run(&[], 1));
            assert!(!run(&[0, 1], 0));
            assert!(run(&[0, 1, 2], 2));
        "#
        }
        "search/enumerate" => {
            r#"
            assert!(run(&[]));
            assert!(run(&[1]));
            assert!(run(&[3, 2, 1]));
            assert!(run(&[9; 4096]));
        "#
        }
        "search/short" => {
            r#"
            assert!(!run(&[]));
            assert!(run(&[4]));
            assert!(run(&[4, 9]));
            assert!(run(&[7; 4096]));
        "#
        }
        "search/later" => {
            r#"
            assert!(!run(&[]));
            assert!(!run(&[4]));
            super::panics("later", || { run(&[4, 9]); });
        "#
        }
        "reduce/checked" | "residual/propagate" => {
            r#"
            assert_eq!(run(&[]), Some(0));
            assert_eq!(run(&[255]), Some(255));
            assert_eq!(run(&[254, 1]), Some(255));
            assert_eq!(run(&[255, 1]), None);
            assert_eq!(run(&[1; 256]), None);
            assert_eq!(run(&[0; 4096]), Some(0));
        "#
        }
        "reduce/plain" => {
            r#"
            assert_eq!(run(&[]), Some(0));
            assert_eq!(run(&[255]), Some(255));
            assert_eq!(run(&[254, 1]), Some(255));
            assert!(std::panic::catch_unwind(|| run(&[255, 1])).is_err());
        "#
        }
        "reduce/fold" => {
            r#"
            assert_eq!(run(&[]), 0);
            assert_eq!(run(&[255, 1]), 0);
            assert_eq!(run(&[1; 257]), 1);
        "#
        }
        "residual/suffix" => {
            r#"
            assert!(!run(&[]));
            assert!(!run(&[0]));
            assert!(!run(&[1, 0]));
            assert!(!run(&[1, 2, 3]));
            assert!(run(&[0, 5]));
            assert!(run(&[1, 2, 0, 9]));
        "#
        }
        "residual/panic" => {
            r#"
            assert!(!run(&[]));
            assert!(!run(&[0]));
            assert!(!run(&[1, 0]));
            assert!(!run(&[1, 2, 3]));
            super::panics("suffix", || { run(&[0, 5]); });
            super::panics("suffix", || { run(&[1, 2, 0, 9]); });
        "#
        }
        "residual/nth" => {
            r#"
            assert!(!run(&[]));
            assert!(!run(&[0, 5]));
            assert!(run(&[0, 5, 7]));
            assert!(!run(&[1, 2, 0, 5]));
            assert!(run(&[1, 2, 0, 5, 7]));
        "#
        }
        _ => panic!("missing Rust witness for {id}"),
    }
}

// Keep observations separate so that the original bodies also run verbatim.
fn observe(source: &mut String, id: &str, body: &str) {
    let (probe, test) = match id {
        "lazy/resource" => (
            format!(
                r#"{body}
            impl Drop for Ticket {{
                fn drop(&mut self) {{
                    super::event(match self.state {{ State::Open => 1, State::Closed => 2 }});
                }}
            }}"#
            ),
            r#"
                run(Ticket { state: State::Open }, &[]);
                super::check(&[1]);
                run(Ticket { state: State::Open }, &[1, 2]);
                super::check(&[1]);
            "#,
        ),
        "search/predicate" => (
            body.replace(
                "Box::new(**x);",
                "Box::new(**x); super::event(*std::hint::black_box(&_heap).as_ref());",
            ),
            r#"
                assert!(!run(&[]));
                super::check(&[]);
                assert!(run(&[8, 7, 6]));
                super::check(&[8]);
            "#,
        ),
        "residual/suffix" => (
            body.replace("if *x == 0", "if { super::event(*x); *x == 0 }")
                .replace("it.next()", "it.next().inspect(|x| super::event(**x))"),
            r#"
                assert!(run(&[1, 2, 0, 9, 7]));
                super::check(&[1, 2, 0, 9]);
                assert!(!run(&[1, 0]));
                super::check(&[1, 0]);
            "#,
        ),
        _ => return,
    };
    assert_ne!(probe, body);
    let name = id.replace('/', "_");
    source.push_str(&format!(
        "mod observed_{name} {{\n{probe}\n#[test] fn record() {{ {test} }} }}\n"
    ));
}

#[test]
fn native_iterator_witnesses() {
    let copy = CopyDir::new("native-iterators");
    let base = fixtures();
    let mut source = String::from(
        r#"
        fn panics(message: &str, call: impl FnOnce() + std::panic::UnwindSafe) {
            let cause = std::panic::catch_unwind(call).unwrap_err();
            assert_eq!(cause.downcast_ref::<&str>().copied(), Some(message));
        }
        thread_local! { static EVENTS: std::cell::RefCell<Vec<u8>> = Default::default(); }
        fn event(item: u8) { EVENTS.with(|e| e.borrow_mut().push(item)); }
        fn check(want: &[u8]) { EVENTS.with(|e| assert_eq!(e.take(), want)); }
    "#,
    );
    let mut count = 0;
    for id in &Suite::read(&base).cases {
        if !ITERATORS.contains(&id.split_once('/').unwrap().0) {
            continue;
        }
        let name = id.replace(['/', '-'], "_");
        let body = strip(&input(&base, id));
        let test = witness(id);
        source.push_str(&format!(
            "mod {name} {{\n{body}\n#[test] fn witness() {{ {test} }} }}\n"
        ));
        observe(&mut source, id, &body);
        count += 1;
    }
    assert!(count >= 12);
    let branches = strip(BRANCHES);
    let interrupted = strip(INTERRUPTED);
    let cfg = strip(&configured(&base));
    source.push_str(&format!(
        r#"
        mod branches {{
            {branches}
            #[test] fn independent() {{
                run(&[1], false);
                run(&[2, 3], true);
                super::panics("one", || run(&[1], true));
                super::panics("one", || run(&[2, 1], true));
                super::panics("one", || run(&[0, 0, 1], true));
            }}
        }}
        mod interrupted {{
            {interrupted}
            #[test] fn receiver_drop() {{
                super::panics("interrupted", || {{ let _ = run(&[]); }});
                super::panics("interrupted", || {{ let _ = run(&[3, 4]); }});
            }}
        }}
        mod disabled {{
            {cfg}
            #[test] fn witness() {{ run(&[]); run(&[9]); }}
        }}
    "#
    ));
    run_native(&copy.0, "iterators", source);
    let enabled = format!(
        r#"
        {cfg}
        #[test] #[should_panic(expected = "mapped")]
        fn witness() {{ run(&[9]); }}
    "#
    );
    run_native_with(
        &copy.0,
        "iterators_fault",
        enabled,
        &["--cfg", "feature=\"fault\""],
    );
}
