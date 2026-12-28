//! Successful roots own their proof footprint. A relay hit depends on an
//! already validated provider in THIS run, never just on an old promise.
use super::{symbols::Node, *};
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Instance {
    pub rules: String,
    pub definition: String,
    pub ty: String,
    pub bound: String,
}

#[derive(Default, Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Evidence {
    #[serde(skip)]
    pub sites: BTreeMap<String, Value>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub instances: BTreeMap<String, Instance>,
    pub visited: BTreeSet<String>,
    pub edges: BTreeSet<(String, String)>,
    pub terminals: BTreeMap<String, BTreeSet<String>>,
    pub exits: BTreeSet<String>,
    pub depth: usize,
    pub steps: usize,
}
#[derive(Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
struct Ledger {
    inputs: BTreeMap<String, String>,
    interfaces: BTreeMap<String, String>,
    roots: BTreeMap<String, Evidence>,
}
#[derive(Default)]
pub struct Analysis {
    pub database: Value,
    /// Current index visibility is independent of whether a proof can be published.
    pub public_symbols: BTreeSet<String>,
    pub root_ids: BTreeSet<String>,
    pub stats: Value,
}

#[derive(Default)]
struct Pass {
    executed: BTreeSet<String>,
    visited: BTreeSet<String>,
    reused: BTreeMap<String, String>,
    failed: BTreeMap<String, Vec<Value>>,
    proofs: BTreeMap<String, Evidence>,
}
impl Pass {
    fn evaluate(&mut self, index: &Index, id: &str) {
        let mut r = Report::default();
        let ev = index.analyze_root(id, &mut r);
        self.executed.insert(id.into());
        self.visited.extend(ev.visited.iter().cloned());
        if !r.diagnostics.is_empty() {
            self.failed.insert(id.into(), r.diagnostics);
        }
        self.proofs.insert(id.into(), ev);
    }
    fn reuse(&mut self, id: &str, ev: Evidence, kind: &str) {
        self.reused.insert(id.into(), kind.into());
        self.proofs.insert(id.into(), ev);
    }
    fn relay(&mut self, id: &str, to: &str, n: usize) -> bool {
        let Some(base) = self.proofs.get(to) else {
            return false;
        };
        if self.failed.contains_key(to)
            || base.visited.contains(id)
            || base.depth >= 48
            || base.steps.saturating_add(8 + n) > 16384
            || base.exits != BTreeSet::from(["normal".to_owned()])
        {
            return false;
        }
        // A relay can only add one frame and a call, optional return and
        // argument reads. Propagate upper bounds for deeper forwarding chains.
        let mut ev = base.clone();
        ev.depth += 1;
        ev.steps += 8 + n;
        ev.visited.insert(id.into());
        ev.edges.insert((id.into(), to.into()));
        self.reuse(id, ev, "interface");
        true
    }
}

impl Index {
    pub(super) fn certify(&self, prior: &Value, r: &mut Report) -> Analysis {
        let nodes = self.nodes();
        let public_symbols = if self.rules.supports_v6() {
            nodes
                .iter()
                .filter(|(_, node)| node.summary["visibility"] == "pub")
                .map(|(id, _)| id.clone())
                .collect()
        } else {
            BTreeSet::new()
        };
        let old: Ledger = serde_json::from_value(prior["ledger"].clone()).unwrap_or_default();
        let inputs: BTreeMap<_, _> = nodes
            .iter()
            .map(|(id, n)| (id.clone(), n.input.clone()))
            .collect();
        let interfaces: BTreeMap<_, _> = nodes
            .iter()
            .map(|(id, n)| (id.clone(), n.interface.clone()))
            .collect();
        let unchanged =
            |id: &String| inputs.contains_key(id) && old.inputs.get(id) == inputs.get(id);
        let mut pass = Pass::default();
        let mut deferred = BTreeMap::new();
        for (id, node) in &nodes {
            if node.summary["declared"].is_null() {
                continue;
            }
            if let Some(ev) = old
                .roots
                .get(id)
                .filter(|ev| ev.visited.contains(id) && !ev.exits.is_empty() && unchanged(id))
            {
                if ev.visited.iter().all(unchanged) {
                    pass.reuse(id, ev.clone(), "footprint");
                    continue;
                }
                if let Some(to) = node
                    .forward
                    .as_ref()
                    .filter(|t| old.interfaces.get(*t) == interfaces.get(*t))
                {
                    deferred.insert(id.clone(), to.clone());
                    continue;
                }
            }
            pass.evaluate(self, id);
        }
        while !deferred.is_empty() {
            // A cycle cannot authorize itself. Force normal L1 in that case.
            let key = deferred
                .iter()
                .find(|(_, target)| !deferred.contains_key(*target))
                .or_else(|| deferred.first_key_value())
                .unwrap()
                .0
                .clone();
            let to = deferred.remove(&key).unwrap();
            if !pass.relay(&key, &to, self.functions[&key].body.sig.inputs.len()) {
                pass.evaluate(self, &key);
            }
        }
        let clean;
        let eligible = if self.mixed.is_some() {
            clean = pass
                .proofs
                .iter()
                .filter(|(_, e)| e.sites.is_empty())
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect();
            &clean
        } else {
            &pass.proofs
        };
        for issues in pass.failed.values() {
            for mut issue in issues.iter().cloned() {
                if self.mixed.is_some() && self.replacements.is_none() {
                    issue.as_object_mut().unwrap().remove("_witness");
                } else if self.rules.supports_v2() && issue["code"] == "MUST_EXIT" {
                    self.suggest(&mut issue, eligible, &pass.failed);
                }
                if let Some(policy) = &self.replacements {
                    self.decorate(&mut issue, policy, eligible, &pass.failed);
                }
                r.diagnostics.push(issue);
            }
        }
        let covered: BTreeSet<_> = pass.proofs.values().flat_map(|p| &p.visited).collect();
        r.checked = covered.len();
        let mut invalidated = BTreeMap::new();
        for (id, hash) in &old.inputs {
            let why = if !nodes.contains_key(id) {
                "removed"
            } else if old.interfaces.get(id) != interfaces.get(id) {
                "interface"
            } else if inputs[id] != *hash {
                "body_or_binding"
            } else if pass.executed.contains(id) {
                "dependency"
            } else {
                continue;
            };
            invalidated.insert(id.clone(), why);
        }
        let stats = json!({"executed":pass.executed,"visited":pass.visited,"reused":pass.reused,
            "invalidated":invalidated,"added":inputs.keys().filter(|k|!old.inputs.contains_key(*k)).collect::<Vec<_>>()});
        let root_ids = pass.proofs.keys().cloned().collect();
        if self.mixed.is_some() {
            let mut rows = summaries(
                nodes,
                &Ledger {
                    roots: pass.proofs.clone(),
                    inputs,
                    interfaces,
                },
            );
            let index = self.inventory(&mut rows, &pass.proofs, &pass.failed);
            if self.trial.is_some() {
                for (id, v) in &pass.proofs {
                    rows[id]["trial_edges"] = json!(v.edges);
                }
            }
            for (id, issues) in &pass.failed {
                if issues.len() == 1
                    && safe_debt(&self.functions[id].body)
                    && rows[id]["evidence"] == "unknown"
                {
                    rows[id]["reviewable"] = json!("literal_shift");
                }
            }
            // Keep the engine result fail-closed even for consumers outside the CLI.
            r.conditional = index["coverage"]["T"] != 0;
            if index["coverage"]["U"] != 0
                && !r.diagnostics.iter().any(|d| d["severity"] == "unknown")
            {
                r.block("UNRESOLVED_EVIDENCE");
            }
            return Analysis {
                root_ids,
                public_symbols,
                database: json!({"symbols":rows,"inventory":index}),
                stats,
            };
        }
        if !pass.failed.is_empty() {
            if let Some(index) = &mut r.diagnostic_index {
                // No failed or partial proof can contribute evidence or inferred edges.
                *index = summaries(nodes, &Ledger::default());
            }
            return Analysis {
                root_ids,
                public_symbols,
                database: Value::Null,
                stats,
            };
        }
        let ledger = Ledger {
            inputs,
            interfaces,
            roots: pass.proofs,
        };
        let symbols = summaries(nodes, &ledger);
        Analysis {
            root_ids,
            public_symbols,
            database: json!({"ledger":ledger,"symbols":symbols}),
            stats,
        }
    }
}

fn summaries(nodes: BTreeMap<String, Node>, ledger: &Ledger) -> Value {
    let mut rows = BTreeMap::new();
    for (id, node) in nodes {
        let mut s = node.summary;
        let mut calls = node.calls;
        let mut contexts = BTreeSet::new();
        let mut instanced = BTreeMap::new();
        for (root, ev) in &ledger.roots {
            for (name, inst) in ev
                .instances
                .iter()
                .filter(|(_, inst)| inst.definition == id)
            {
                let entry = instanced
                    .entry(name)
                    .or_insert_with(|| (inst, BTreeSet::new(), BTreeMap::new()));
                for (from, to) in &ev.edges {
                    if from == name {
                        entry.1.insert(to);
                    }
                }
                for seen in &ev.visited {
                    entry.2.insert(seen, ledger.inputs.get(seen));
                }
            }
            if ev.visited.contains(&id) {
                contexts.insert(root);
            }
            for (from, to) in &ev.edges {
                if *from == id && !ev.instances.contains_key(to) {
                    calls.insert(to.clone());
                }
            }
        }
        let root = ledger.roots.get(&id);
        let status = if root.is_some() {
            "verified"
        } else if !contexts.is_empty() {
            "contextual"
        } else {
            "unverified"
        };
        s["evidence"] = json!(status);
        s["contexts"] = json!(contexts);
        for (name, (inst, targets, deps)) in instanced {
            let dependencies = digest(json!(deps).to_string());
            let key = digest(json!([1, inst, targets, dependencies]).to_string());
            s["instances"][name] = json!({"definition":id,"ty":inst.ty,"bound":inst.bound,
                "calls":targets,"key":key,"version":1,"rules":inst.rules,"dependencies":dependencies});
        }
        s["calls"] = json!(calls);
        s["opaque"] = json!(node.opaque);
        s["relay"] = json!(node.forward);
        // Inference is scoped to observed successful L1 executions. It never
        // upgrades an undeclared effect into an exported promise.
        s["inferred"] = if contexts.is_empty() {
            Value::Null
        } else {
            json!({"scope":status,"modeled_alloc_seen":false,"modeled_panic_seen":false})
        };
        s["exits"] = if let Some(ev) = root {
            Value::Array(
                ev.exits
                    .iter()
                    .map(|label| {
                        json!({"exit":label,
                "discharged":s["declared"]["must_consume"],"evidence":"static_path"})
                    })
                    .collect(),
            )
        } else {
            Value::Null
        };
        rows.insert(id, s);
    }
    json!(rows)
}

// Only a literal u32 shifted by a known in-range literal qualifies. A
// general unsupported expression may hide a call or a failing branch.
fn safe_debt(f: &syn::ItemFn) -> bool {
    use syn::{BinOp, Expr, Lit, Stmt};
    let [Stmt::Expr(Expr::Binary(x), None)] = f.block.stmts.as_slice() else {
        return false;
    };
    let literal = |e: &Expr| match e {
        Expr::Lit(v) if v.attrs.is_empty() => match &v.lit {
            Lit::Int(i) if i.suffix() == "u32" => i.base10_parse::<u32>().ok(),
            _ => None,
        },
        _ => None,
    };
    f.sig.inputs.is_empty()
        && f.sig.generics.params.is_empty()
        && x.attrs.is_empty()
        && matches!(x.op, BinOp::Shl(_) | BinOp::Shr(_))
        && literal(&x.left).is_some()
        && literal(&x.right).is_some_and(|r| r < 32)
}
