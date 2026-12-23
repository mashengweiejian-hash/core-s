//! Protocol 2 has observations, never an oracle. Validate the entire trace
//! before accepting even a failing prefix as a shrink candidate.
use super::*;
use core_spec::observation_id;
use serde::{Deserialize, Serialize};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    reset: BTreeMap<String, Value>,
    rules: Vec<String>,
}
fn shape(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Array(x), Value::Array(y)) => {
            !x.is_empty()
                && x.len() <= 64
                && x.len() == y.len()
                && x.iter().zip(y).all(|(l, r)| !l.is_array() && shape(l, r))
        }
        (Value::Bool(_), Value::Bool(_)) => true,
        _ => a.as_u64().is_some() && b.as_u64().is_some(),
    }
}
fn require(ok: bool) -> Result<()> {
    ok.then_some(()).ok_or("INVALID_OBSERVER")
}
pub fn ids(j: &Judge) -> Result<Vec<String>> {
    let d = j.domain.invariant.as_ref().ok_or("MISSING_OBSERVER")?;
    require(!d.reset.is_empty() && d.reset.len() <= 64 && d.rules.len() <= 32)?;
    for (name, v) in &d.reset {
        require(observation_id("always", "unchanged", &[name]).is_some() && shape(v, v))?;
    }
    let mut ids = vec![];
    for c in &j.clauses {
        let id = match &c.expected {
            Some(v) => observation_id(&c.outcome, "eq", &[&c.field, &v.to_string()]),
            None => observation_id(&c.outcome, "unchanged", &[&c.field]),
        }
        .ok_or("INVALID_CLAUSE")?;
        ids.push(id)
    }
    ids.extend(d.rules.iter().cloned());
    let mut seen = BTreeSet::new();
    for id in &ids {
        let parts = id.split(':').collect::<Vec<_>>();
        let [when, op, args @ ..] = parts.as_slice() else {
            return Err("INVALID_RULE");
        };
        require(observation_id(when, op, args).as_ref() == Some(id) && seen.insert(id))?;
        let field = |n: usize| d.reset.get(args[n]).ok_or("MISSING_PROJECTION");
        match *op {
            "count" | "before_event" => (),
            "unchanged" => {
                field(0)?;
            }
            "eq" => require(shape(
                field(0)?,
                &serde_json::from_str(args[1]).map_err(|_| "BAD_VALUE")?,
            ))?,
            "same" => require(shape(field(0)?, field(1)?))?,
            "le" | "lt" => require(field(0)?.is_u64() && field(1)?.is_u64())?,
            _ => require(field(0)?.is_u64())?,
        }
    }
    Ok(ids)
}
pub fn complete(j: &Judge) -> bool {
    ids(j).is_ok_and(|ids| ids.iter().all(|k| j.hits.contains_key(k)))
}
fn valid(row: &Value, a: &Action, reset: &BTreeMap<String, Value>, previous: &Value) -> Result<()> {
    require(
        row.as_object().is_some_and(|m| m.len() == 6)
            && row["op"] == a.op
            && row["args"] == json!(a.args),
    )?;
    require(
        row["before"] == *previous
            && row["actual"].as_object().is_some_and(|m| m.len() == 1)
            && row["actual"]["code"].is_u64(),
    )?;
    let after = row["after"].as_object().ok_or("MISSING_PROJECTION")?;
    require(
        after.len() == reset.len()
            && reset
                .iter()
                .all(|(k, v)| after.get(k).is_some_and(|w| shape(v, w))),
    )?;
    let events = row["events"].as_array().ok_or("MISSING_EVENTS")?;
    require(
        events.len() <= 256
            && events.iter().all(|x| {
                x.as_str()
                    .is_some_and(|n| observation_id("always", "count", &[n, "0"]).is_some())
            }),
    )
}
fn holds(op: &str, x: &[&str], row: &Value, timeline: &[&Value]) -> bool {
    let k = x[0];
    let post = &row["after"];
    let n = post[k].as_u64().unwrap_or_default();
    let num = |i: usize| x[i].parse::<u64>().unwrap_or_default();
    match op {
        "unchanged" => row["before"][k] == post[k],
        "eq" => serde_json::from_str::<Value>(x[1]).is_ok_and(|v| post[k] == v),
        "same" => post[k] == post[x[1]],
        "le" => n <= post[x[1]].as_u64().unwrap(),
        "lt" => n < post[x[1]].as_u64().unwrap(),
        "range" => (num(1)..=num(2)).contains(&n),
        "at_most" => n <= num(1),
        "nondecreasing" => n >= row["before"][k].as_u64().unwrap(),
        "count" => {
            row["events"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|e| **e == k)
                .count() as u64
                == num(1)
        }
        // The first required event must precede every occurrence of the second.
        "before_event" => timeline
            .iter()
            .position(|e| **e == x[1])
            .is_none_or(|i| timeline[..i].iter().any(|e| **e == k)),
        _ => false,
    }
}
pub fn inspect(j: &mut Judge, seq: &Sequence, rows: &Value) -> Result<Option<Value>> {
    inspect_hits(j, seq, rows, |_, _| {})
}

// A content address authenticates the bytes, not the claimed cause. Recompute
// the first violation from the saved observations without counting old hits.
pub(super) fn replay_target<'a>(
    j: &Judge,
    seq: &Sequence,
    record: &'a Value,
) -> Result<(u64, &'a str)> {
    let saved = &record["minimal"];
    let failure = &saved["failure"];
    let root = &failure["root"];
    let step = failure["step"].as_u64().ok_or("INVALID_RECORD")?;
    let rule = root["rule"].as_str().ok_or("INVALID_RECORD")?;
    if record["original"]["failure"]["root"] != *root
        || inspect(&mut j.clone(), seq, &saved["trace"])
            .map_err(|_| "INVALID_RECORD")?
            .as_ref()
            != Some(failure)
    {
        return Err("INVALID_RECORD");
    }
    Ok((step, rule))
}

pub(super) fn inspect_hits(
    j: &mut Judge,
    seq: &Sequence,
    rows: &Value,
    mut on_hit: impl FnMut(u64, &str),
) -> Result<Option<Value>> {
    let steps = rows
        .as_array()
        .filter(|s| s.len() == seq.len())
        .ok_or("INCOMPLETE_SEQUENCE")?;
    let rules = ids(j)?;
    let reset = &j.domain.invariant.as_ref().unwrap().reset;
    let start = json!(reset);
    let mut last = &start;
    for (a, row) in seq.iter().zip(steps) {
        valid(row, a, reset, last)?;
        last = &row["after"];
    }
    let mut timeline = Vec::new();
    for (i, (a, row)) in seq.iter().zip(steps).enumerate() {
        timeline.extend(row["events"].as_array().unwrap());
        if j.domain.ops[a.op].symbol != j.subject {
            continue;
        }
        let code = &row["actual"]["code"];
        let outcome = if code == 0 { "on_ok" } else { "on_err" };
        *j.observed.entry(outcome.into()).or_default() += 1;
        for rule in &rules {
            let parts = rule.split(':').collect::<Vec<_>>();
            if parts[0] != "always" && parts[0] != outcome {
                continue;
            }
            if parts[1] == "before_event"
                && !row["events"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|e| e == parts[3])
            {
                continue;
            }
            on_hit(i as u64, rule);
            *j.hits.entry(rule.clone()).or_default() += 1;
            if !holds(parts[1], &parts[2..], row, &timeline) {
                let mut path = parts[2].to_owned();
                if parts[1] == "unchanged" {
                    let k = parts[2];
                    if let Some(a) = row["before"][k].as_array() {
                        if let Some(n) = a
                            .iter()
                            .enumerate()
                            .position(|(n, v)| v != &row["after"][k][n])
                        {
                            path.push_str(&format!("/{n}"));
                        }
                    }
                }
                return Ok(Some(
                    json!({"step":i,"root":{"mode":"invariant","symbol":j.subject,"rule":rule,"exit":outcome,"code":code,
                "path":path},"observation":row}),
                ));
            }
        }
    }
    Ok(None)
}

#[cfg(test)]
mod tests;
