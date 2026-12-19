use core_engine::Report;

#[test]
fn conditional_evidence_never_yields_a_successful_engine_verdict() {
    let mut r = Report {
        roots: 2,
        checked: 2,
        conditional: true,
        ..Report::default()
    };
    let (exit, body) = r.finish("mixed");
    assert_eq!(exit, 2);
    assert_eq!(body["status"], "CONDITIONAL");
    r = Report {
        roots: 2,
        checked: 2,
        conditional: true,
        ..Report::default()
    };
    r.block("UNAPPROVED_BUILD");
    assert_eq!(r.finish("mixed").1["status"], "UNKNOWN");
}
