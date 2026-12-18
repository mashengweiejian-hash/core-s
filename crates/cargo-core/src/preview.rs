//! Untrusted suggestions do not enter the proof database. The explicitly
//! negotiated view requires a clean proof of the whole edited root set.
mod shadow;
use crate::{
    build, l2,
    options::Options,
    project::Project,
    snapshot::{Snapshot, Toolchain},
};
use core_engine::{Advice, Analysis, Report};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    time::{Duration, Instant},
};

#[derive(Default)]
struct Cost {
    attempts: usize,
    checks: usize,
    tests: usize,
    counterexamples: usize,
    failures: std::collections::BTreeMap<&'static str, usize>,
}
struct Preview<'a> {
    original: &'a Project,
    options: &'a Options,
    snapshot: &'a Snapshot,
    tools: &'a Toolchain,
    roots: &'a BTreeSet<String>,
    cost: Cost,
    deadline: Instant,
}

enum Verdict {
    Keep(&'static str),
    Discard,
}

fn allowed(o: &Options, d: &Value, op: &Value) -> bool {
    if !o.allowed.is_empty() && !op["symbol"].as_str().is_some_and(|s| o.allowed.contains(s)) {
        return false;
    }
    let Some(policy) = &o.policy else { return true };
    let has = |key: &str, v: &Value| policy[key].as_array().is_some_and(|s| s.contains(v));
    d["public_site"] == true
        && has("symbols", &d["symbol"])
        && has("symbols", &op["symbol"])
        && has("paths", &op["call_path"])
        && op["arguments"]
            .as_array()
            .is_some_and(|args| args.iter().all(|a| has("bindings", a)))
        && op["establishes"]
            .as_array()
            .is_none_or(|terms| terms.iter().all(|t| has("terminals", &t["terminal"])))
}

fn edge(db: &Value, d: &Value, op: &Value) -> bool {
    let Some(id) = d["symbol"].as_str() else {
        return false;
    };
    let edge = json!([d["site"]["scope"], op["symbol"]]);
    db["ledger"]["roots"][id]["edges"]
        .as_array()
        .is_some_and(|e| e.contains(&edge))
}

impl Preview<'_> {
    fn behavior(
        &mut self,
        q: &Project,
        trial: &Options,
        s: &Snapshot,
        db: &Value,
        d: &Value,
        op: &Value,
    ) -> Option<Verdict> {
        let root = d["symbol"].as_str()?;
        let mut subjects = BTreeSet::from([root]);
        for name in [&d["site"]["scope"], &op["symbol"]] {
            let id = name.as_str()?;
            if db["symbols"][id]["declared"]["pending_l2"]
                .as_array()
                .is_some_and(|x| !x.is_empty())
            {
                subjects.insert(id);
            }
        }
        let mut covered = false;
        for id in subjects {
            let lib = id.split("::").next()?;
            if !q.adapters.contains_key(lib) {
                continue;
            }
            let mut opts = trial.clone();
            opts.command = "verify".into();
            opts.seed = Some(7);
            opts.symbol = Some(id.into());
            if !db["symbols"][id]["declared"]["pending_l2"]
                .as_array()
                .is_some_and(|x| !x.is_empty())
            {
                // An integration target alone does not bind a subject.
                return None;
            }
            self.cost.tests += 1;
            let outcome = l2::evaluate(&opts, q, s, db);
            match outcome.status {
                "BOUNDED_PASS" => covered |= id == root,
                "COUNTEREXAMPLE" => {
                    self.cost.counterexamples += 1;
                    let root = &outcome.data["counterexample"]["minimal"]["failure"]["root"];
                    let class = if root["rule"] != "reference_model" {
                        "contract"
                    } else if root["code"] != root["expected_code"] {
                        "return_code"
                    } else {
                        "observation"
                    };
                    *self.cost.failures.entry(class).or_default() += 1;
                    return Some(Verdict::Discard);
                }
                _ => return None,
            }
        }
        Some(Verdict::Keep(if covered {
            "BOUNDED_PASS"
        } else {
            "UNVERIFIED"
        }))
    }
    fn trial(&mut self, d: &Value, op: &Value) -> Option<Verdict> {
        let p = self.original;
        let s = self.snapshot;
        let shadow = shadow::Shadow::stage(p, s, d, op)?;
        let mut o = self.options.clone();
        o.manifest = Some(shadow.0.join("Cargo.toml").to_str()?.into());
        o.preview_target = Some(if o.agent_v2 {
            shadow.0.join("target")
        } else {
            p.target.clone()
        });
        if o.agent_v2 {
            o.deadline = Some(self.deadline)
        }
        let q = shadow.rebind(p, &o)?;
        let snap = q.snapshot(self.tools).ok()?;
        let mut r = Report::default();
        self.cost.checks += 1;
        if !build::check(&q, &o, &snap.id, &mut r).ok()? {
            return Some(Verdict::Discard);
        }
        // No recursive recommendations, no Store, no replay record.
        let requirement = if o.agent_v2 {
            Some(Advice::Recheck {
                scope: d["site"]["scope"].as_str()?.into(),
                offset: usize::try_from(d["site"]["start"].as_u64()?).ok()?,
                symbol: op["symbol"].as_str()?.into(),
                nonzero: if op["nonzero"].is_null() {
                    vec![]
                } else {
                    serde_json::from_value(op["nonzero"].clone()).ok()?
                },
            })
        } else {
            None
        };
        let a = core_engine::check_with_operations(
            &q.root,
            q.units.values().cloned().collect(),
            &snap.sources,
            &Value::Null,
            o.rules,
            requirement,
            &mut r,
        );
        if !o.agent_v2 {
            let ok = r.checked > 0
                && r.diagnostics.iter().all(|v| {
                    v["severity"] == "warning"
                        || (v["symbol"] != ""
                            && v["symbol"] != d["symbol"]
                            && v["symbol"] != d["site"]["scope"]
                            && v["symbol"] != op["symbol"])
                });
            return Some(if ok {
                Verdict::Keep("UNVERIFIED")
            } else {
                Verdict::Discard
            });
        }
        if a.root_ids != *self.roots
            || a.database.is_null()
            || !edge(&a.database, d, op)
            || r.diagnostics.iter().any(|v| v["severity"] != "warning")
        {
            return Some(Verdict::Discard);
        }
        let verdict = self.behavior(&q, &o, &snap, &a.database, d, op)?;
        let now = shadow.rebind(p, &o)?.snapshot(self.tools).ok()?;
        (now.id == snap.id && Instant::now() < self.deadline).then_some(verdict)
    }

    fn filter(&mut self, d: &mut Value) {
        let o = self.options;
        let Some(mut ops) = d["available_operations"].as_array().cloned() else {
            return;
        };
        d["available_operations"] = json!([]);
        if o.disabled {
            d["operations_status"] = json!(if o.agent_v2 {
                "disabled"
            } else {
                "unavailable"
            });
            return;
        }
        let unavailable = if o.agent_v2 {
            "incomplete"
        } else {
            "unavailable"
        };
        if d["operations_status"] == "unavailable" {
            d["operations_status"] = json!(unavailable);
        }
        ops.retain(|v| allowed(o, d, v));
        if ops.len() + self.cost.attempts > o.limit.unwrap_or(8) {
            d["operations_status"] = json!(unavailable);
            return;
        }
        let mut proven = vec![];
        for mut op in ops {
            if o.agent_v2 && Instant::now() >= self.deadline {
                d["operations_status"] = json!(unavailable);
                return;
            }
            self.cost.attempts += 1;
            match self.trial(d, &op) {
                Some(Verdict::Keep(status)) => {
                    if o.agent_v2 {
                        op["behavior"] = json!(status);
                    }
                    proven.push(op)
                }
                Some(Verdict::Discard) => (),
                None => {
                    d["operations_status"] = json!(unavailable);
                    return;
                }
            }
        }
        d["available_operations"] = json!(proven);
    }
}

pub fn verify(
    p: &Project,
    o: &Options,
    s: &Snapshot,
    tools: &Toolchain,
    report: &mut Report,
    a: &mut Analysis,
) {
    let start = Instant::now();
    let mut preview = Preview {
        original: p,
        options: o,
        snapshot: s,
        tools,
        roots: &a.root_ids,
        cost: Cost::default(),
        deadline: start + Duration::from_millis(o.timeout_ms.unwrap_or(120000)),
    };
    for d in &mut report.diagnostics {
        preview.filter(d)
    }
    if preview.cost.attempts > 0 {
        a.stats["previews"] = json!(preview.cost.attempts);
    }
    if o.agent_v2 && o.stats {
        a.stats["advice"] = json!({"attempts":preview.cost.attempts,"cargo_checks":preview.cost.checks,
            "adapter_builds":preview.cost.tests,"counterexamples":preview.cost.counterexamples,"failures":preview.cost.failures,
            "elapsed_ms":start.elapsed().as_millis(),"diagnostic_bytes":json!(report.diagnostics).to_string().len()});
    }
}
