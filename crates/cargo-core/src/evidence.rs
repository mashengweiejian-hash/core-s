//! v3 local receipts. Queries can read this invocation's index even when the
//! workspace has no releasable proof. No graph is read from persistent storage.
use crate::{agent, Options, Session};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    process::ExitCode,
};

type Roots = BTreeMap<String, Value>;

pub(crate) fn projection(db: &Value) -> Value {
    let mut roots = Roots::new();
    for (id, row) in db["symbols"].as_object().into_iter().flatten() {
        if !row["grade"].is_null() {
            roots.insert(id.clone(),json!({"evidence":row["evidence"],"grade":row["grade"],"boundaries":row["boundaries"],
                "reasons":row["reasons"],"footprint":row["footprint"]}));
        }
    }
    json!(roots)
}

pub(crate) fn impact(name: &str, db: &Value, roots: &Roots) -> Option<Value> {
    let mut callers = BTreeSet::new();
    let mut recheck = BTreeSet::new();
    let mut affected = Roots::new();
    if let Some(key) = name.strip_prefix("boundary:") {
        for (id, row) in roots {
            for item in row["boundaries"]
                .as_array()?
                .iter()
                .filter(|x| x["id"] == key)
            {
                affected.insert(id.clone(), row.clone());
                for site in item["sites"].as_array()? {
                    let mut path = site["path"].as_array()?.iter().rev().skip(1);
                    callers.insert(path.next()?.as_str()?.to_owned());
                    recheck.extend(path.map(|v| v.as_str().unwrap().to_string()));
                }
            }
        }
        if affected.is_empty() {
            return None;
        }
    } else {
        db["symbols"].get(name)?;
        recheck.insert(name.to_string());
        loop {
            let mut changed = false;
            for (source, v) in db["symbols"].as_object()? {
                for target in v["calls"].as_array()? {
                    if target == name {
                        callers.insert(source.clone());
                    }
                    if recheck.contains(target.as_str()?) {
                        changed |= recheck.insert(source.clone());
                    }
                }
            }
            if !changed {
                break;
            }
        }
        for (id, row) in roots {
            if recheck.contains(id) || row["footprint"].as_array()?.iter().any(|v| v == name) {
                affected.insert(id.clone(), row.clone());
            }
        }
    }
    recheck.extend(callers.iter().cloned());
    recheck.extend(affected.keys().cloned());
    Some(
        json!({"id":name,"direct":callers,"recheck":recheck,"dependent_roots":affected.keys().collect::<Vec<_>>(),"roots":affected}),
    )
}

fn lookup(body: &mut Value, o: &Options, db: &Value, roots: &Roots) -> u8 {
    let name = o.symbol.as_deref().unwrap();
    if o.command == "query" {
        let code = agent::answer(body, "query", name, db, &Value::Null);
        if code != 0 {
            return code;
        }
    } else if let Some(result) = impact(name, db, roots) {
        body["result"] = result;
    } else {
        body["status"] = json!("NOT_FOUND");
        return 2;
    }
    body["status"] = json!("FOUND");
    0
}

pub fn finish(job: Session, o: &Options) -> ExitCode {
    let db = &job.analysis.database;
    let (mut code, mut body) = job.report.finish(&job.id);
    body["schema"] = json!("core.agent.v3");
    // Keep the rule identity on v0.6 receipts and preserve the v0.5 shape.
    if o.rules.supports_v6() {
        body["rules"] = json!(o.rules.name());
    }
    if o.bare().is_some() && !job.stale {
        body["platform"] = job.platform.clone();
        body["l2"] = json!({"status":"NOT_RUN","reason":"CROSS_TARGET","executed":false});
    }
    if o.public_scope {
        body["public_symbols"] = json!(job.analysis.public_symbols);
    }
    body["command"] = json!(o.command);
    let available = db["inventory"]["coverage"]["complete"] == true && !job.stale && code != 3;
    let mut roots = Roots::new();
    if available {
        let mut inv = db["inventory"].clone();
        let cov = inv["coverage"].take();
        for name in job.analysis.root_ids {
            roots.insert(name.clone(), db["symbols"][&name].clone());
        }
        if code == 0 && cov["U"] != 0 {
            code = 2;
            body["status"] = json!("UNKNOWN");
        }
        if code == 0 && cov["T"] != 0 {
            code = 2;
            body["status"] = json!("CONDITIONAL");
        }
        body["coverage"] = cov;
        if o.lib {
            body["coverage"]["scope"] = job.platform["scope"].clone();
            if body["coverage"]["R"] == 0 && code == 0 {
                code = 2;
                body["status"] = json!("UNKNOWN");
            }
        }
        body["inventory"] = inv;
        body["roots"] = json!(roots);
        if o.stats {
            body["cache"] = job.analysis.stats
        }
    } else {
        if job.stale {
            body["status"] = json!("STALE");
        }
        body["coverage"] = json!({"complete":false});
        body["inventory"] = Value::Null;
        if code == 0 {
            code = 2;
            body["status"] = json!("UNKNOWN");
        }
    }
    body["workspace_status"] = body["status"].clone();
    match o.command.as_str() {
        "query" | "impact" if available => code = lookup(&mut body, o, db, &roots),
        "query" | "impact" => body["index_available"] = json!(false),
        "verify" | "replay" => {
            body["l1"] = json!({"status":body["workspace_status"],"snapshot":job.id});
            if let Some(result) = job.level_two.filter(|_| available) {
                code = result.code;
                body["status"] = json!(result.status);
                body["l2"] = result.data;
            } else {
                body["l2"] = json!({"status":"NOT_RUN","reason":"L1_REQUIRED"});
                if o.bare().is_some() || o.rules.supports_v8() {
                    body["l2"]["executed"] = json!(false);
                }
            }
        }
        "check" => {
            let status = if o.disabled || o.bare().is_some() {
                "disabled"
            } else if body["diagnostics"]
                .as_array()
                .is_some_and(|ds| ds.iter().any(|d| d["operations_status"] == "incomplete"))
            {
                "incomplete"
            } else if available {
                "complete"
            } else {
                "unavailable"
            };
            body["suggestions"] = json!({"status":status});
            if available && o.stats {
                if let Some(a) = job.preview.advice {
                    body["cache"]["advice"] = a;
                }
                if o.preview_stats {
                    body["preview_cache"] = Value::Array(job.preview.stages);
                }
            }
        }
        _ => (),
    }
    body["strict_exit_code"] = json!(code);
    let waiver = if o.advisory {
        job.workspace
            .as_deref()
            .and_then(|root| crate::governance::waiver(root, &body, o.rules))
    } else {
        None
    };
    body["waived"] = json!(waiver.is_some());
    if waiver.is_some() {
        code = 0;
    }
    body["waiver_reasons"] = waiver.unwrap_or_else(|| json!({}));
    body["effective_exit_code"] = json!(code);
    println!("{body}");
    ExitCode::from(code)
}
