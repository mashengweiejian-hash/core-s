use core_engine::Report;
use serde_json::json;

#[test]
fn no_roots_never_passes() {
    assert_eq!(Report::default().finish("test").0, 2);
}

#[test]
fn full_order_and_non_destructive_aggregation() {
    for (unknown, violation, fault, exit) in [
        (false, false, false, 0),
        (true, false, false, 2),
        (true, true, false, 1),
        (true, true, true, 3),
    ] {
        let mut r = Report {
            roots: 1,
            checked: 1,
            fault,
            ..Report::default()
        };
        if unknown {
            r.block("MISSING_CONTRACT");
        }
        if violation {
            r.issue(
                "ALLOC",
                "EXPLICIT_HEAP_REQUEST",
                "x",
                json!({"file":"x.rs","start":1,"end":2}),
                &[],
            );
        }
        let (code, report) = r.finish("test");
        assert_eq!(code, exit);
        assert_eq!(report["coverage"]["unknown"], usize::from(unknown));
        assert_eq!(
            report["diagnostics"].as_array().unwrap().len(),
            usize::from(unknown) + usize::from(violation)
        );
    }
}
