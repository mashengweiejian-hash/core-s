//! Read the committed/current graph only. All names in output are canonical.
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

type Graph = BTreeMap<String, BTreeSet<String>>;
fn expand(g: &Graph, key: &str) -> BTreeSet<String> {
    let mut seen = BTreeSet::new();
    let mut todo = vec![key.to_owned()];
    while let Some(id) = todo.pop() {
        if seen.insert(id.clone()) {
            todo.extend(g.get(&id).into_iter().flatten().cloned());
        }
    }
    seen.remove(key);
    seen
}
fn impact(id: &str, db: &Value, change: &Value) -> Value {
    let mut reverse = Graph::new();
    let mut forward = Graph::new();
    let mut opaque = BTreeSet::new();
    for (from, v) in db["symbols"].as_object().unwrap() {
        if v["opaque"] == true {
            opaque.insert(from);
        }
        for to in v["calls"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            reverse.entry(to.into()).or_default().insert(from.clone());
            forward.entry(from.clone()).or_default().insert(to.into());
        }
    }
    let dependents = expand(&reverse, id);
    let direct = reverse.entry(id.into()).or_default();
    let indirect: BTreeSet<_> = dependents.difference(direct).collect();
    let mut if_body = BTreeSet::new();
    let mut boundary = BTreeSet::new();
    let mut potential = BTreeSet::new();
    for (root, ev) in db["ledger"]["roots"].as_object().unwrap() {
        if root == id || dependents.contains(root) {
            potential.insert(root);
        }
        if root == id {
            if_body.insert(root);
            continue;
        }
        if !ev["visited"]
            .as_array()
            .is_some_and(|v| v.iter().any(|s| s == id))
        {
            continue;
        }
        if db["symbols"][root]["relay"].is_string() {
            boundary.insert(root);
        } else {
            if_body.insert(root);
        }
    }
    json!({"id":id,"direct":direct,"indirect":indirect,"transitive":dependents,
        "dependencies":forward.get(id).cloned().unwrap_or_default(),"transitive_dependencies":expand(&forward,id),
        "body_change_recheck":if_body,"interface_revalidation":boundary,
        "interface_change_candidates":potential,"opaque_definitions":opaque,
        "conservative_scope":if opaque.is_empty(){"resolved_calls_and_observed_drops"}else{"workspace_for_unresolved_edges"},
        "last_change":change})
}

pub fn answer(out: &mut Value, cmd: &str, name: &str, db: &Value, change: &Value) -> u8 {
    let symbols = db["symbols"].as_object().unwrap();
    let candidates: Vec<_> = if symbols.contains_key(name) {
        vec![name]
    } else {
        symbols
            .keys()
            .filter(|k| k.ends_with(&format!("::{name}")))
            .map(String::as_str)
            .collect()
    };
    let [id] = &candidates[..] else {
        out["status"] = json!(if candidates.is_empty() {
            "NOT_FOUND"
        } else {
            "AMBIGUOUS"
        });
        out["candidates"] = json!(candidates);
        return 2;
    };
    out["result"] = if cmd == "query" {
        symbols[*id].clone()
    } else {
        impact(id, db, change)
    };
    0
}
