//! Keep the inventory, declarations, L1 evidence and L2 *availability*
//! separate. No evidence on one axis can cancel a loss on another.
use super::{side::Side, *};
use std::collections::{BTreeMap, VecDeque};

type Index = BTreeMap<String, Vec<String>>;
fn is_root(r: &Value) -> bool {
    !r["declared"].is_null()
}
fn stable(r: &Value) -> Option<String> {
    let entry = r["entry"].as_str()?;
    Some(json!([r["scope"], entry]).to_string())
}
fn ids(s: &Side) -> Index {
    let mut ids = Index::new();
    for (name, r) in &s.symbols {
        if let Some(key) = stable(r) {
            ids.entry(key).or_default().push(name.clone());
        }
    }
    ids
}
fn reverse(s: &Side) -> Index {
    let mut g = Index::new();
    for (name, r) in &s.symbols {
        for call in r["calls"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            g.entry(call.into()).or_default().push(name.clone());
        }
    }
    g
}
// Each traversal is entirely local to one revision. Only endpoints are merged.
fn witnesses(s: &Side, g: &Index, row: &Value, label: &str, out: &mut BTreeMap<String, Value>) {
    let Some(id) = row["symbol"].as_str() else {
        return;
    };
    let mut q = VecDeque::from([vec![id]]);
    let mut seen = BTreeSet::from([id]);
    while let Some(path) = q.pop_front() {
        for caller in g.get(path[0]).into_iter().flatten() {
            if !seen.insert(caller.as_str()) {
                continue;
            }
            let mut next = vec![caller.as_str()];
            next.extend_from_slice(&path);
            let scope = &s.symbols[caller]["scope"];
            let key = json!([scope, caller]).to_string();
            let witness = out
                .entry(key)
                .or_insert_with(|| json!({"symbol":caller,"scope":scope,"base":null,"head":null}));
            witness[label] = json!(next);
            q.push_back(next);
        }
    }
}
fn canonical(raw: &str) -> String {
    let text = raw.split_whitespace().collect::<String>();
    if let Some((clause, tail)) = text.trim_end_matches(')').rsplit_once(',') {
        if clause.contains(",eq(") {
            let literal = tail.replace('_', "");
            let (digits, radix) = ["0x", "0b", "0o"]
                .into_iter()
                .zip([16, 2, 8])
                .find_map(|(p, r)| literal.strip_prefix(p).map(|v| (v, r)))
                .unwrap_or((&literal, 10));
            let n = digits.chars().take_while(|c| c.is_digit(radix)).count();
            if let Ok(v) = u128::from_str_radix(&digits[..n], radix) {
                return format!("{clause},{v}))");
            }
        }
    }
    text
}
fn terms(r: &Value, field: &str) -> BTreeSet<String> {
    r["declared"][field]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(canonical)
        .collect()
}
fn sources(r: &Value) -> BTreeSet<String> {
    r["trust"]
        .as_array()
        .into_iter()
        .flatten()
        .map(Value::to_string)
        .collect()
}
#[derive(Default)]
struct Delta {
    losses: BTreeSet<&'static str>,
    gains: BTreeSet<&'static str>,
    review: BTreeSet<&'static str>,
}
fn declarations(a: &Value, b: &Value, d: &mut Delta) {
    for (key, lost, gained) in [
        ("no_alloc", "NO_ALLOC_REMOVED", "NO_ALLOC_ADDED"),
        ("no_panic", "NO_PANIC_REMOVED", "NO_PANIC_ADDED"),
    ] {
        match (a["declared"][key] == true, b["declared"][key] == true) {
            (true, false) => {
                d.losses.insert(lost);
            }
            (false, true) => {
                d.gains.insert(gained);
            }
            _ => (),
        }
    }
    let x = terms(a, "must_consume");
    let y = terms(b, "must_consume");
    if !x.is_subset(&y) {
        d.losses.insert("OBLIGATION_REMOVED");
    }
    if !y.is_subset(&x) {
        d.gains.insert("OBLIGATION_ADDED");
    }
    for key in x.intersection(&y) {
        let old = &a["declared"]["resources"][key];
        let new = &b["declared"]["resources"][key];
        if old != new {
            if ["state", "type", "initial"]
                .iter()
                .any(|k| old[*k] != new[*k])
            {
                d.review.insert("RESOURCE_REVIEW");
            } else if let (Some(u), Some(v)) =
                (old["terminals"].as_array(), new["terminals"].as_array())
            {
                if u.iter().all(|t| v.contains(t)) {
                    d.losses.insert("TERMINALS_WIDENED");
                } else if !v.iter().all(|t| u.contains(t)) {
                    d.review.insert("RESOURCE_REVIEW");
                }
            }
        }
    }
    let x = terms(a, "pending_l2");
    let y = terms(b, "pending_l2");
    if !x.is_subset(&y) {
        if y.len() < x.len() || y.is_subset(&x) {
            d.losses.insert("POSTCONDITION_REMOVED");
        } else {
            d.review.insert("POSTCONDITION_REVIEW");
        }
    } else if x != y {
        d.gains.insert("POSTCONDITION_ADDED");
    }
}
fn behavior(a: &Value, b: &Value, d: &mut Delta) {
    let old = &a["behavior"];
    let new = &b["behavior"];
    if old["status"] != "declared" {
        return;
    }
    if new["status"] == "invalid" {
        d.losses.insert("BINDING_INVALID");
    } else if new["status"] != "declared" {
        d.losses.insert("ADAPTER_REMOVED");
    } else {
        if a["entry"] != b["entry"] || old["explicit"] == true && new["explicit"] != true {
            d.losses.insert("ADAPTER_REBOUND");
        }
        if old["mode"] == "reference" && new["mode"] == "invariant" {
            d.losses.insert("REFERENCE_REMOVED");
        }
        if old["tests"] != new["tests"] {
            d.review.insert("ADAPTER_CONTENT_CHANGED");
        }
        if terms(a, "pending_l2").len() > terms(b, "pending_l2").len() {
            d.losses.insert("COVERAGE_REDUCED");
        }
    }
}
fn evidence(a: &Value, b: &Value, d: &mut Delta) {
    let before = &a["evidence"];
    let after = &b["evidence"];
    if before == "verified" && after != "verified" {
        d.losses.insert(match after.as_str() {
            Some("trusted_boundary") => "VERIFIED_TO_TRUSTED",
            Some("violation") => "VERIFIED_TO_REJECT",
            _ => "VERIFIED_TO_UNKNOWN",
        });
    } else if before != "violation" && after == "violation" {
        d.losses.insert("NEW_VIOLATION");
    } else if before != "verified" && after == "verified" {
        d.gains.insert("VERIFIED");
    }
    if !sources(b).is_subset(&sources(a)) {
        d.losses.insert("TRUST_CHANGED");
    }
}
fn classify(a: &Value, b: &Value, s: &Side) -> Delta {
    let mut d = Delta::default();
    if a.is_null() {
        d.gains.insert("ENTRY_ADDED");
        if b["evidence"] == "violation" {
            d.losses.insert("NEW_VIOLATION");
        }
        if !sources(b).is_empty() {
            d.losses.insert("TRUST_CHANGED");
        }
    } else if b.is_null() {
        let name = a["symbol"].as_str().unwrap_or_default();
        if s.inactive.iter().any(|i| {
            i == name
                || name
                    .strip_prefix(i)
                    .is_some_and(|rest| rest.starts_with("::"))
        }) {
            d.losses.insert("ENTRY_INACTIVE");
        } else if s.symbols.contains_key(name) {
            d.review.insert("AMBIGUOUS_ENTRY");
        } else {
            d.losses.insert("ENTRY_REMOVED");
        }
    } else if !is_root(b) {
        d.losses.insert("CONTRACT_REMOVED");
    } else {
        declarations(a, b, &mut d);
        evidence(a, b, &mut d);
        let shape = |r: &Value| {
            r["signature"]
                .as_str()
                .map(|s| s.split_once('(').map_or(s, |(_, args)| args).to_owned())
        };
        if shape(a) != shape(b) {
            d.review.insert("SIGNATURE_REVIEW");
        }
        if a["symbol"] != b["symbol"] {
            d.gains.insert("ENTRY_MOVED");
        }
        if a["public"] == true && b["public"] != true {
            d.losses.insert("PUBLIC_ENTRY_LOST");
        }
    }
    if !d.review.contains("AMBIGUOUS_ENTRY") {
        behavior(a, b, &mut d);
    }
    d
}
fn record(a: &Value, b: &Value, kind: &str, impact: Vec<Value>, d: &Delta) -> Value {
    let compact = |r: &Value| {
        let mut v = r.clone();
        if let Some(o) = v.as_object_mut() {
            o.remove("calls");
        }
        v
    };
    json!({"match":kind,"before":compact(a),"after":compact(b),"regressions":d.losses,"additions":d.gains,
        "review":d.review,"impact":impact})
}
pub(super) fn compare(a: &Side, b: &Side) -> (u8, Value) {
    let (left, right) = (ids(a), ids(b));
    let (old, new) = (reverse(a), reverse(b));
    let mut gaps: BTreeSet<String> = a.gaps.union(&b.gaps).cloned().collect();
    let mut matched = BTreeMap::new();
    let mut taken = BTreeSet::new();
    // Reserve stable matches first, before any exact-name fallback.
    for (k, ids) in &left {
        if let ([from], Some([to])) = (ids.as_slice(), right.get(k).map(Vec::as_slice)) {
            matched.insert(from, to);
            taken.insert(to);
        }
    }
    let mut records = Vec::new();
    let mut loss = false;
    let mut add = |x: &Value, y: &Value, kind: &str| {
        let d = classify(x, y, b);
        let mut paths = BTreeMap::new();
        witnesses(a, &old, x, "base", &mut paths);
        witnesses(b, &new, y, "head", &mut paths);
        loss |= !d.losses.is_empty();
        gaps.extend(d.review.iter().map(|v| v.to_string()));
        records.push(record(x, y, kind, paths.into_values().collect(), &d));
    };
    for (id, x) in a.symbols.iter().filter(|(_, r)| is_root(r)) {
        if let Some(to) = matched.get(id) {
            add(x, &b.symbols[*to], "stable_id");
        } else if let Some(y) = b.symbols.get(id).filter(|y| {
            !taken.contains(id) && x["scope"] == y["scope"] && x["signature"] == y["signature"]
        }) {
            taken.insert(id);
            add(x, y, "exact");
        } else {
            add(x, &Value::Null, "unmatched");
        }
    }
    for (id, y) in b.symbols.iter().filter(|(_, r)| is_root(r)) {
        if !taken.contains(id) {
            add(&Value::Null, y, "added");
        }
    }
    if records.is_empty() {
        gaps.insert("NO_ROOTS".into());
    }
    let exit = if loss {
        1
    } else if !gaps.is_empty() {
        2
    } else {
        0
    };
    (
        exit,
        json!({"base":a.meta,"head":b.meta,"records":records,"incomplete":gaps,
        "graph_complete":!gaps.contains("INCOMPLETE_GRAPH")}),
    )
}
