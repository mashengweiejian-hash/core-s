//! Untrusted suggestions do not enter the proof database. The explicitly
//! negotiated view requires a clean proof of the whole edited root set.
pub(crate) mod pool;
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
    original_db: &'a Value,
    roots: &'a BTreeSet<String>,
    cost: Cost,
    meter: pool::Meter,
    deadline: Instant,
}

enum Verdict {
    Keep(Option<Value>),
    Incomplete(&'static str),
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
    if !db["inventory"].is_null() {
        return db["symbols"][id]["trial_edges"]
            .as_array()
            .is_some_and(|e| e.contains(&edge));
    }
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
        let mut covered = None;
        for id in subjects {
            let lib = id.split("::").next()?;
            if !q.adapters.contains_key(lib) {
                continue;
            }
            let mut opts = trial.clone();
            opts.command = "verify".into();
            opts.seed = Some(7);
            opts.symbol = Some(id.into());
            opts.invariant = q
                .bindings
                .get(id)
                .is_some_and(|row| row["mode"] == "invariant");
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
                "BOUNDED_PASS" => {
                    if id == root {
                        let z = &outcome.data;
                        covered = Some(json!({
                            "mode":if opts.invariant {"invariant"}else{"reference"},
                            "reference_checked":!opts.invariant,
                            "clause_hits":z["clause_hits"],"domain":z["domain"],
                            "bounds":z["bounds"],"scope":z["scope"],"seed":z["seed"],
                            "attempts":z["attempts"]
                        }));
                    }
                }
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
                _ if opts.agent_v3 => {
                    let code = match outcome.data["reason"].as_str() {
                        Some("ADAPTER_MODE") => "ADAPTER_MODE",
                        Some("ADAPTER_TRUNCATED") => "ADAPTER_TRUNCATED",
                        Some("UNBOUND_ADAPTER") => "UNBOUND_ADAPTER",
                        _ => "L2_INCOMPLETE",
                    };
                    return Some(Verdict::Incomplete(code));
                }
                _ => return None,
            }
        }
        Some(Verdict::Keep(covered))
    }
    fn trial(&mut self, d: &Value, op: &Value) -> Option<Verdict> {
        let p = self.original;
        let s = self.snapshot;
        let shadow = shadow::Shadow::stage(p, s, d, op)?;
        let mut o = self.options.clone();
        o.manifest = Some(shadow.0.join("Cargo.toml").to_str()?.into());
        let experimental = o.rules.supports_v4();
        o.preview_target = Some(if o.agent_v2 || experimental {
            shadow.0.join("target")
        } else {
            p.target.clone()
        });
        if o.agent_v2 || experimental {
            o.deadline = Some(self.deadline)
        }
        if o.agent_v3 {
            o.shadow_owners = p
                .units
                .iter()
                .map(|(id, u)| (u.name.clone(), id.clone()))
                .collect();
        }
        let q = shadow.rebind(p, &o)?;
        let snap = q.snapshot(self.tools).ok()?;
        let mut r = Report::default();
        self.cost.checks += 1;
        if experimental {
            self.populate(&shadow.0, &o)?;
        }
        let clock = Instant::now();
        let mut units = build::Counts::default();
        let built = build::observed(&q, &o, &snap.id, &mut r, &mut units).ok()?;
        if let Some(row) = self.meter.rows.last_mut() {
            row["cargo_us"] = json!(clock.elapsed().as_micros());
            row["deps"] = json!(units.deps);
            row["fresh"] = json!(units.fresh);
            row["business"] = json!(units.business);
        }
        let clock = Instant::now();
        if !built {
            return Some(Verdict::Discard);
        }
        // No recursive recommendations, no Store, no replay record.
        let requirement = if o.agent_v2 || o.agent_v3 {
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
            if o.agent_v3 {
                Some(Advice::Mixed(
                    snap.binding["governance"]["entries"].clone(),
                    Box::new(requirement?),
                ))
            } else {
                requirement
            },
            &mut r,
        );
        if let Some(row) = self.meter.rows.last_mut() {
            row["l1_us"] = json!(clock.elapsed().as_micros());
        }
        if !o.agent_v2 && !o.agent_v3 {
            if experimental
                && (a.root_ids != *self.roots
                    || shadow.rebind(p, &o)?.snapshot(self.tools).ok()?.id != snap.id)
            {
                return None;
            }
            let ok = r.checked > 0
                && r.diagnostics.iter().all(|v| {
                    v["severity"] == "warning"
                        || (v["symbol"] != ""
                            && v["symbol"] != d["symbol"]
                            && v["symbol"] != d["site"]["scope"]
                            && v["symbol"] != op["symbol"])
                });
            return Some(if ok {
                Verdict::Keep(None)
            } else {
                Verdict::Discard
            });
        }
        if o.agent_v3 {
            let new = &a.database["symbols"];
            let clean = |id: &Value| {
                id.as_str()
                    .is_some_and(|n| new[n]["evidence"] == "verified")
            };
            if !clean(&d["symbol"])
                || !clean(&op["symbol"])
                || a.database["inventory"]["coverage"]["U"] != 0
                || self.roots.iter().any(|id| {
                    let old = &self.original_db["symbols"][id];
                    old["boundaries"] != new[id]["boundaries"]
                        || (old["evidence"] == "trusted_boundary"
                            && new[id]["evidence"] != "trusted_boundary")
                })
            {
                return Some(Verdict::Discard);
            }
        }
        if a.root_ids != *self.roots
            || a.database.is_null()
            || !edge(&a.database, d, op)
            || r.diagnostics.iter().any(|v| v["severity"] != "warning")
        {
            return Some(Verdict::Discard);
        }
        let clock = Instant::now();
        crate::binding::validate(&q, &snap, &a.database).ok()?;
        let verdict = self.behavior(&q, &o, &snap, &a.database, d, op)?;
        if let Some(row) = self.meter.rows.last_mut() {
            row["l2_us"] = json!(clock.elapsed().as_micros());
        }
        let now = shadow.rebind(p, &o)?.snapshot(self.tools).ok()?;
        let clock = Instant::now();
        drop(shadow);
        if let Some(row) = self.meter.rows.last_mut() {
            row["destroy_us"] = json!(clock.elapsed().as_micros());
        }
        (now.id == snap.id && Instant::now() < self.deadline).then_some(verdict)
    }

    fn filter(&mut self, d: &mut Value) {
        let o = self.options;
        let Some(mut ops) = d["available_operations"].as_array().cloned() else {
            return;
        };
        d["available_operations"] = json!([]);
        if o.disabled {
            d["operations_status"] = json!(if o.agent_v2 || o.agent_v3 {
                "disabled"
            } else {
                "unavailable"
            });
            return;
        }
        let unavailable = if o.agent_v2 || o.agent_v3 {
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
            if (o.agent_v2 || o.rules.supports_v4()) && Instant::now() >= self.deadline {
                d["operations_status"] = json!(unavailable);
                return;
            }
            self.cost.attempts += 1;
            match self.trial(d, &op) {
                Some(Verdict::Keep(verified)) => {
                    if o.agent_v2 || o.agent_v3 {
                        op["behavior"] = json!(if verified.is_some() {
                            "BOUNDED_PASS"
                        } else {
                            "UNVERIFIED"
                        });
                    }
                    if o.agent_v3 {
                        if let Some(evidence) = verified {
                            op["verification"] = evidence;
                        }
                    }
                    proven.push(op)
                }
                Some(Verdict::Incomplete(code)) => {
                    d["operations_status"] = json!("incomplete");
                    d["operations_error"] = json!(code);
                    return;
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

/// Per-command counters. Never serialize the meter into the proof store.
#[derive(Default)]
pub struct Output {
    pub checks: usize,
    pub builds: usize,
    pub stages: Vec<Value>,
    pub advice: Option<Value>,
}

pub fn verify(
    p: &Project,
    o: &Options,
    s: &Snapshot,
    tools: &Toolchain,
    report: &mut Report,
    a: &mut Analysis,
) -> Output {
    let start = Instant::now();
    let mut preview = Preview {
        original: p,
        options: o,
        snapshot: s,
        tools,
        original_db: &a.database,
        roots: &a.root_ids,
        cost: Cost::default(),
        meter: pool::Meter::default(),
        deadline: start + Duration::from_millis(o.timeout_ms.unwrap_or(120000)),
    };
    for d in &mut report.diagnostics {
        preview.filter(d)
    }
    if preview.cost.attempts > 0 {
        a.stats["previews"] = json!(preview.cost.attempts);
    }
    let mut output = Output {
        checks: preview.cost.checks,
        builds: preview
            .meter
            .rows
            .iter()
            .filter(|row| row["source"] == "built")
            .count(),
        ..Output::default()
    };
    if o.preview_stats {
        output.stages = preview.meter.rows;
    }
    if (o.agent_v2 || o.agent_v3) && o.stats {
        let advice = json!({"attempts":preview.cost.attempts,"cargo_checks":preview.cost.checks,
            "adapter_builds":preview.cost.tests,"counterexamples":preview.cost.counterexamples,"failures":preview.cost.failures,
            "elapsed_ms":start.elapsed().as_millis(),"diagnostic_bytes":json!(report.diagnostics).to_string().len()});
        if o.rules.supports_v4() {
            output.advice = Some(advice);
        } else {
            // Preserve previously shipped rule identities verbatim.
            a.stats["advice"] = advice;
        }
    }
    output
}
