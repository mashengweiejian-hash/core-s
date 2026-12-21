//! Generic L2 verification. The integration target supplies its domain,
//! observable transitions and, in reference mode, an independent expected trace.
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};
pub mod adapter;
mod contract;
mod domain;
mod evidence;
mod invariant;
pub mod storage;
mod worker;
use contract::{clauses, Judge};
use domain::*;
pub use evidence::{load, save};
use worker::Worker;
pub type Result<T> = std::result::Result<T, &'static str>;

pub struct Request<'a> {
    pub binary: &'a Path,
    pub cwd: &'a Path,
    pub subject: &'a str,
    pub snapshot: &'a str,
    pub identity: &'a str,
    pub source: &'a [String],
    pub seed: u64,
    pub replay: Option<&'a Value>,
}
pub struct Response {
    pub status: &'static str,
    pub details: Value,
    pub record: Option<Value>,
}

fn run_one(worker: &Worker, judge: &mut Judge, seq: &Sequence) -> Result<(Value, Option<Value>)> {
    let trace = worker.run(seq)?;
    let failure = judge.inspect(seq, &trace)?;
    Ok((trace, failure))
}

fn replay(
    worker: &Worker,
    judge: &mut Judge,
    record: &Value,
    alphabet: &[Action],
    identity: &str,
) -> Result<Response> {
    if record["identity"] != identity
        || record["domain"] != json!(judge.domain)
        || record["symbol"] != judge.subject
    {
        return Err("REPLAY_BINDING_CHANGED");
    }
    let seq: Sequence = serde_json::from_value(record["minimal"]["sequence"].clone())
        .map_err(|_| "INVALID_RECORD")?;
    if seq.is_empty() || seq.len() > LENGTH || !seq.iter().all(|a| alphabet.contains(a)) {
        return Err("REPLAY_INPUT_INVALID");
    }
    let (trace, violation) = if judge.domain.protocol == 2 {
        let (step, rule) = invariant::replay_target(judge, &seq, record)?;
        let trace = worker.run(&seq)?;
        // Earlier actions can hit the same clause. Only the saved action
        // discharges this replay, and new violations always take precedence.
        let mut covered = false;
        let failure = invariant::inspect_hits(judge, &seq, &trace, |i, id| {
            covered |= i == step && id == rule;
        })?;
        if failure.is_none() && !covered {
            return Err("NO_REPLAY_COVERAGE");
        }
        (trace, failure)
    } else {
        run_one(worker, judge, &seq)?
    };
    let original = &record["minimal"]["failure"]["root"];
    let reproduced = violation.as_ref().is_some_and(|v| v["root"] == *original);
    if violation.is_none() && judge.observed.is_empty() {
        return Err("NO_REPLAY_COVERAGE");
    }
    Ok(Response {
        status: if violation.is_some() {
            "COUNTEREXAMPLE"
        } else {
            "BOUNDED_PASS"
        },
        details: json!({"attempts":1,"origin_snapshot":record["snapshot"],"original_root":original,
            "sequence":seq,"trace":trace,"failure":violation,"reproduced":reproduced,
            "different_failure":violation.is_some()&&!reproduced,"scope":"saved_sequence_only"}),
        record: None,
    })
}
fn search(
    worker: &Worker,
    judge: &mut Judge,
    req: &Request,
    alphabet: &[Action],
) -> Result<Response> {
    let mut state = req.seed;
    let samples = (0..SAMPLES).map(|_| sample(alphabet, &mut state));
    let mut attempts = 0;
    let bounds = json!({"random":SAMPLES,"random_length":LENGTH,"exhaustive_depth":EXHAUSTIVE,
        "alphabet_size":alphabet.len(),"shrink_limit":SEARCH_LIMIT,"order":"length, operation index, numeric arguments"});
    for seq in samples.chain(shortlex(alphabet, EXHAUSTIVE)) {
        attempts += 1;
        let (rows, violation) = run_one(worker, judge, &seq)?;
        let Some(fail) = violation else { continue };
        let original = json!({"sequence":seq,"failure":fail,"trace":rows});
        let mut minimal = original.clone();
        let mut tried = 0;
        let mut other = 0;
        let mut certified = false;
        // Exhaustively execute every earlier word. Even a smaller failing
        // input is ineligible if it changes the operation, clause or cause.
        for candidate in shortlex(alphabet, seq.len()).take(SEARCH_LIMIT) {
            tried += 1;
            let (trace, found) = run_one(worker, judge, &candidate)?;
            if let Some(found) = found {
                if found["root"] == fail["root"] {
                    minimal = json!({"sequence":candidate,"failure":found,"trace":trace});
                    certified = true;
                    break;
                }
                other += 1;
            }
        }
        let confirm: Sequence =
            serde_json::from_value(minimal["sequence"].clone()).map_err(|_| "INVALID_RECORD")?;
        let (repeat, again) = run_one(worker, judge, &confirm)?;
        if repeat != minimal["trace"] || again.as_ref() != Some(&minimal["failure"]) {
            return Err("NONDETERMINISTIC_TRACE");
        }
        let mut record = json!({"schema":"core.ce.v1","identity":req.identity,"symbol":req.subject,"snapshot":req.snapshot,
          "seed":req.seed,"domain":judge.domain,"clauses":req.source,"original":original,"minimal":minimal,
          "shrink":{"attempts":tried,"different_roots_skipped":other,"shortlex_minimum":certified,"confirmed":true}});
        if judge.domain.protocol == 2 {
            record["schema"] = json!("core.ce.v2");
            record["mode"] = json!("invariant");
            record["ids"] = json!(invariant::ids(judge)?);
        }
        return Ok(Response {
            status: "COUNTEREXAMPLE",
            details: json!({"attempts":attempts,"bounds":bounds,"counterexample":record}),
            record: Some(record),
        });
    }
    if !judge.complete() {
        return Err("UNEXERCISED_CLAUSE");
    }
    Ok(Response {
        status: "BOUNDED_PASS",
        details: json!({"attempts":attempts,"bounds":bounds,
        "scope":"generated_sequences","domain":judge.domain}),
        record: None,
    })
}

pub fn run(req: &Request) -> Result<Response> {
    run_until(req, None)
}

pub fn run_until(req: &Request, deadline: Option<std::time::Instant>) -> Result<Response> {
    execute(req, deadline, false, None)
}
pub fn execute(
    req: &Request,
    deadline: Option<std::time::Instant>,
    invariant_mode: bool,
    independent: Option<&BTreeSet<String>>,
) -> Result<Response> {
    if invariant_mode && independent.is_none() {
        return Err("NO_INDEPENDENT_PROOF");
    }
    let terms = clauses(req.source)?;
    let (worker, domain) = Worker::start(req.binary, req.cwd, deadline, invariant_mode)?;
    let alphabet = domain.alphabet(req.subject)?;
    let mut judge = Judge {
        subject: req.subject,
        domain: &domain,
        clauses: terms,
        hits: BTreeMap::new(),
        observed: BTreeMap::new(),
    };
    if let Some(allowed) = independent {
        if domain.ops.iter().any(|op| !allowed.contains(&op.symbol)) {
            return Err("UNPROVED_ACTION");
        }
    }
    if invariant_mode {
        let ids = invariant::ids(&judge)?;
        if req
            .replay
            .is_some_and(|r| r["ids"] != json!(ids) || r["clauses"] != json!(req.source))
        {
            return Err("REPLAY_BINDING_CHANGED");
        }
    }
    let mut res = if let Some(record) = req.replay {
        replay(&worker, &mut judge, record, &alphabet, req.identity)?
    } else {
        search(&worker, &mut judge, req, &alphabet)?
    };
    worker.finish()?;
    let d = &mut res.details;
    if invariant_mode {
        d["mode"] = json!("invariant");
        d["ids"] = json!(invariant::ids(&judge)?);
        d["reference_checked"] = json!(false);
    }
    d["symbol"] = json!(req.subject);
    d["seed"] = json!(req.seed);
    d["snapshot"] = json!(req.snapshot);
    d["clause_hits"] = json!(judge.hits);
    d["observed_exits"] = json!(judge.observed);
    d["evidence"] = json!("bounded_execution");
    Ok(res)
}
