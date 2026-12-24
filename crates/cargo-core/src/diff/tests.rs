use super::{compare::compare, side::Side, *};
const ROOT: &str = "lib::write";

fn root(name: &str) -> Value {
    json!({"symbol":name,"scope":{"source":"a/Cargo.toml","package":"owner","target":"lib"},
        "signature":format!("fn {name} ()"),"entry":null,"public":true,
        "declared":{"no_alloc":true,"no_panic":true,"pending_l2":[],"must_consume":[]},
        "behavior":{"status":"absent","executed":false},"trust":[],"calls":[],"evidence":"verified"})
}
fn caller(name: &str, targets: &[&str]) -> Value {
    let mut r = root(name);
    r["declared"] = Value::Null;
    r["calls"] = json!(targets);
    r
}
fn side(rows: &[Value]) -> Side {
    Side {
        meta: json!({}),
        inactive: vec![],
        gaps: BTreeSet::new(),
        symbols: rows
            .iter()
            .map(|r| (r["symbol"].as_str().unwrap().to_string(), r.clone()))
            .collect(),
    }
}
fn compare_one(x: &Value, y: &Value, exit: u8, losses: &[&str]) -> Value {
    let (code, v) = compare(
        &side(std::slice::from_ref(x)),
        &side(std::slice::from_ref(y)),
    );
    assert_eq!(code, exit, "{v}");
    assert_eq!(v["records"][0]["regressions"], json!(losses));
    v
}
#[test]
fn obligations_and_equivalent_clauses() {
    let mut x = root(ROOT);
    x["declared"]["must_consume"] = json!(["a", "b"]);
    x["declared"]["pending_l2"] = json!([
        "ensures (on_ok,eq(a, 0x10))",
        "ensures(on_err, unchanged(b))"
    ]);
    let mut y = x.clone();
    y["declared"]["pending_l2"] =
        json!(["ensures(on_err,unchanged(b))", "ensures(on_ok,eq(a,16))"]);
    y["declared"]["must_consume"] = json!(["b", "a"]);
    compare_one(&x, &y, 0, &[]);
    y["declared"]["no_panic"] = json!(false);
    y["declared"]["must_consume"] = json!(["b"]);
    y["declared"]["pending_l2"] = json!(["ensures(on_err,unchanged(b))"]);
    compare_one(
        &x,
        &y,
        1,
        &[
            "NO_PANIC_REMOVED",
            "OBLIGATION_REMOVED",
            "POSTCONDITION_REMOVED",
        ],
    );
    compare_one(&y, &x, 0, &[]);
    let mut z = y.clone();
    z["declared"]["pending_l2"] = json!(["ensures(on_ok,eq(a,17))"]);
    compare_one(&y, &z, 2, &[]);
}
#[test]
fn scope_and_identity() {
    let mut x = root(ROOT);
    x["entry"] = json!("submit");
    let mut y = root("lib::record");
    y["entry"] = json!("submit");
    assert_eq!(
        compare_one(&x, &y, 0, &[])["records"][0]["match"],
        "stable_id"
    );
    y["scope"]["package"] = json!("second");
    let v = compare_one(&x, &y, 1, &["ENTRY_REMOVED"]);
    assert_eq!(v["records"][1]["match"], "added");
    y = x.clone();
    y["scope"]["source"] = json!("foreign/Cargo.toml");
    assert_eq!(compare_one(&x, &y, 2, &[])["records"][1]["match"], "added");
    y = x.clone();
    y["entry"] = Value::Null;
    y["signature"] = json!("fn write (n: u32)");
    assert_eq!(
        compare_one(&x, &y, 2, &[])["records"][0]["match"],
        "unmatched"
    );
}
#[test]
fn mode_binding_and_scope_loss() {
    let mut x = root(ROOT);
    x["entry"] = json!("debit");
    x["declared"]["pending_l2"] = json!(["a", "b"]);
    x["behavior"] = json!({"status":"declared","explicit":true,"mode":"reference","tests":"same","executed":false});
    compare_one(&x, &x, 0, &[]);
    for (field, value, rc, losses) in [
        ("status", "invalid", 1, vec!["BINDING_INVALID"]),
        ("mode", "invariant", 1, vec!["REFERENCE_REMOVED"]),
        ("tests", "changed", 2, vec![]),
        ("status", "absent", 1, vec!["ADAPTER_REMOVED"]),
    ] {
        let mut y = x.clone();
        y["behavior"][field] = json!(value);
        compare_one(&x, &y, rc, &losses);
    }
    let mut y = x.clone();
    y["entry"] = json!("transfer");
    compare_one(&x, &y, 1, &["ADAPTER_REBOUND"]);
    y = x.clone();
    y["declared"]["pending_l2"] = json!(["a"]);
    compare_one(&x, &y, 1, &["COVERAGE_REDUCED", "POSTCONDITION_REMOVED"]);
}
#[test]
fn distinct_graphs_cycles_and_shortest_paths() {
    let mut x = root(ROOT);
    x["calls"] = json!(["lib::shared"]);
    let via = caller("lib::via", &[ROOT]);
    let shared = caller("lib::shared", &[ROOT, "lib::via"]);
    let old = side(&[
        x.clone(),
        via.clone(),
        shared.clone(),
        caller("lib::old", &["lib::via"]),
    ]);
    let mut y = x;
    y["declared"]["no_alloc"] = json!(false);
    let new = side(&[
        y,
        shared,
        caller("lib::via", &[]),
        caller("lib::cross", &["lib::via"]),
        caller("lib::new", &["lib::shared"]),
    ]);
    let (rc, doc) = compare(&old, &new);
    assert_eq!(rc, 1);
    let rows = doc["records"][0]["impact"].as_array().unwrap();
    assert_eq!(rows.len(), 4);
    assert!(rows
        .iter()
        .all(|r| r["symbol"] != "lib::cross" && r["symbol"] != ROOT));
    let path = |id: &str| rows.iter().find(|r| r["symbol"] == id).unwrap();
    assert_eq!(path("lib::shared")["base"], json!(["lib::shared", ROOT]));
    assert_eq!(path("lib::shared")["head"], path("lib::shared")["base"]);
    assert_eq!(
        path("lib::old")["base"],
        json!(["lib::old", "lib::via", ROOT])
    );
    assert!(path("lib::old")["head"].is_null());
    assert_eq!(
        path("lib::new")["head"],
        json!(["lib::new", "lib::shared", ROOT])
    );
    assert!(path("lib::new")["base"].is_null());
}
#[test]
fn trust_sources_and_strict_priority() {
    let mut x = root(ROOT);
    let mut y = x.clone();
    y["evidence"] = json!("trusted_boundary");
    y["trust"] = json!([{"id":"fee","digest":"d1"}]);
    compare_one(&x, &y, 1, &["TRUST_CHANGED", "VERIFIED_TO_TRUSTED"]);
    x = y.clone();
    y["trust"][0]["digest"] = json!("d2");
    compare_one(&x, &y, 1, &["TRUST_CHANGED"]);
    let a = side(&[root(ROOT)]);
    let mut b = side(&[root(ROOT)]);
    b.gaps.insert("INCOMPLETE_GRAPH".into());
    let (rc, d) = compare(&a, &b);
    assert_eq!(rc, 2);
    assert_eq!(d["graph_complete"], false);
    b.symbols.get_mut(ROOT).unwrap()["evidence"] = json!("unknown");
    let (rc, d) = compare(&a, &b);
    assert_eq!(rc, 1);
    assert_eq!(d["incomplete"], json!(["INCOMPLETE_GRAPH"]));
}
#[test]
fn stale_receipt_never_counts_as_a_comparison() {
    let doc = json!({"snapshot":"old"});
    assert!(side::same_snapshot(&doc, "old").is_ok());
    assert!(matches!(
        side::same_snapshot(&doc, "new"),
        Err(Blocked("STALE"))
    ));
}
#[test]
fn wider_terminal_set_weakens_consumption() {
    let mut x = root(ROOT);
    x["declared"]["must_consume"] = json!(["a"]);
    x["declared"]["resources"] =
        json!({"a":{"type":"T","state":"s","initial":"held","terminals":["done"]}});
    let mut y = x.clone();
    y["declared"]["resources"]["a"]["terminals"] = json!(["done", "abandoned"]);
    compare_one(&x, &y, 1, &["TERMINALS_WIDENED"]);
    compare_one(&y, &x, 0, &[]);
}
