use super::*;
fn data(extra: &[&str]) -> Domain {
    serde_json::from_value(
        json!({"protocol":2,"ops":[{"symbol":"edit","args":[[0,1]]}],
    "invariant":{"reset":{"x":1,"limit":3,"ready":true},"rules":extra}}),
    )
    .unwrap()
}
fn judge(d: &Domain) -> Judge<'_> {
    Judge {
        subject: "edit",
        domain: d,
        clauses: clauses(&[
            "ensures(on_err, unchanged(x))".into(),
            "ensures(on_ok, eq(ready,true))".into(),
        ])
        .unwrap(),
        hits: BTreeMap::new(),
        observed: BTreeMap::new(),
    }
}
fn rows() -> Value {
    json!([
     {"op":0,"args":[0],"actual":{"code":0},"events":["open"],"before":{"x":1,"ready":true,"limit":3},"after":{"x":2,"ready":true,"limit":3}},
     {"op":0,"args":[1],"actual":{"code":1},"events":["abort"],"before":{"x":2,"ready":true,"limit":3},"after":{"x":2,"ready":true,"limit":3}}
    ])
}
#[test]
fn relations_sequence_and_hits() {
    let d = data(&[
        "always:le:x:limit",
        "on_ok:count:open:1",
        "always:before_event:open:abort",
        "always:range:x:0:3",
        "always:nondecreasing:x",
    ]);
    let seq = d.alphabet("edit").unwrap();
    let mut j = judge(&d);
    assert!(!j.complete());
    assert_eq!(j.inspect(&seq, &rows()), Ok(None));
    assert!(j.complete());
    for (p, v, cause) in [
        ("/1/after/x", json!(3), "on_err:unchanged:x"),
        ("/1/events", json!([]), ""),
        ("/0/events", json!(["open", "open"]), "on_ok:count:open:1"),
        (
            "/0/events",
            json!(["abort", "open"]),
            "always:before_event:open:abort",
        ),
        ("/1/after/limit", json!(1), "always:le:x:limit"),
        ("/1/after/x", json!(4), "on_err:unchanged:x"),
    ] {
        let mut v0 = rows();
        *v0.pointer_mut(p).unwrap() = v;
        let mut j = judge(&d);
        let err = j.inspect(&seq, &v0).unwrap();
        if cause.is_empty() {
            assert!(!j.complete());
        } else {
            assert_eq!(err.unwrap()["root"]["rule"], cause);
        }
    }
}
#[test]
fn no_prefix_or_oracle_injection() {
    let d = data(&[]);
    let seq = d.alphabet("edit").unwrap();
    for (p, v) in [
        ("/1/before/x", json!(1)),
        ("/1/after", json!({})),
        ("/1/actual", json!({"ok":true})),
        ("/1/after/x", json!("2")),
        ("/1/args", json!([0])),
        ("/1/op", json!(1)),
        ("/1/events", json!(null)),
    ] {
        let mut v0 = rows();
        v0[0]["after"]["ready"] = json!(false);
        v0[1]["before"]["ready"] = json!(false);
        *v0.pointer_mut(p).unwrap() = v;
        assert!(judge(&d).inspect(&seq, &v0).is_err());
    }
    let mut v = rows();
    v[0]["expected"] = v[0]["actual"].clone();
    assert!(judge(&d).inspect(&seq, &v).is_err());
    assert!(judge(&d).inspect(&seq, &json!([])).is_err());
    for bad in [
        "always:le:x:missing",
        "always:eq:x:true",
        "always:exec:x",
        "always:range:x:5:2",
        "always:count:event:01",
        "on_err:unchanged:x",
    ] {
        assert!(ids(&judge(&data(&[bad]))).is_err());
    }
}

#[test]
fn replay_only_counts_the_original_event_at_its_saved_step() {
    let rule = "always:before_event:open:abort";
    let d = data(&[rule]);
    let seq = d.alphabet("edit").unwrap();
    let mut broken = rows();
    broken[0]["events"] = json!([]);
    let cause = inspect(&mut judge(&d), &seq, &broken).unwrap().unwrap();
    let mut saved = json!({"minimal":{"trace":broken,"failure":cause},
                           "original":{"failure":cause}});
    let mut j = judge(&d);
    let (step, id) = replay_target(&j, &seq, &saved).unwrap();
    assert_eq!((step, id), (1, rule));
    assert!(j.hits.is_empty() && j.observed.is_empty());

    for (events, expected) in [(json!([]), false), (json!(["abort"]), true)] {
        let mut repaired = rows();
        repaired[1]["events"] = events;
        let mut matched = false;
        let failure = inspect_hits(&mut j, &seq, &repaired, |i, name| {
            matched |= (i, name) == (step, id);
        });
        assert_eq!(failure, Ok(None));
        assert_eq!(matched, expected);
    }
    saved["minimal"]["failure"]["step"] = json!(0);
    assert_eq!(replay_target(&j, &seq, &saved), Err("INVALID_RECORD"));
}
