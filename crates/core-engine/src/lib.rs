//! Rebind every build. Only successful L1 proof records may cross invocations.
mod aliases;
mod alternatives;
mod audit;
mod boundary;
mod layout;
mod local;
mod members;
mod nominal;
pub use boundary::{boundary_signature, guard_profile};
mod constants;
pub use constants::text_inputs;
mod declarations;
mod dispatch;
mod imports;
mod index;
mod inventory;
mod operations;
mod proof;
mod resolve;
mod rules;
mod source;
mod survey;
pub use rules::Rules;
pub use source::source_path;
pub use survey::{survey_library, survey_library_with_rules};
mod symbols;
mod walk;
pub use proof::Analysis;

use proc_macro2::Span;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
};

#[derive(Debug, Clone)]
pub struct Unit {
    pub name: String,
    pub src: PathBuf,
    pub deps: BTreeMap<String, String>,
    pub contract_macro: bool,
    pub features: BTreeSet<String>,
}
#[derive(Default)]
pub struct Report {
    pub diagnostics: Vec<Value>,
    /// Opt-in navigation only. Never included in finish(), proofs or cache records.
    pub diagnostic_index: Option<Value>,
    pub pending: Vec<String>,
    pub roots: usize,
    pub checked: usize,
    pub fault: bool,
    pub conditional: bool,
}
pub fn location(file: &str, span: Span) -> Value {
    let bytes = span.byte_range();
    json!({"file":file,"start":bytes.start,"end":bytes.end})
}
impl Report {
    pub fn issue(&mut self, code: &str, reason: &str, symbol: &str, span: Value, path: &[String]) {
        let unknown = code == "UNKNOWN";
        self.diagnostics.push(json!({
            "source":"core","code":code,"reason":reason,"level":"L1","symbol":symbol,
            "span":span,"secondary":[],"path":path,"message":reason,
            "severity":if unknown{"unknown"}else{"error"},
            "evidence":if unknown{"incomplete"}else{"static_path"}
        }));
    }
    pub fn block(&mut self, why: &str) {
        self.issue("UNKNOWN", why, "", location("", Span::call_site()), &[]);
    }
    pub fn finish(self, snapshot: &str) -> (u8, Value) {
        let unknown = self
            .diagnostics
            .iter()
            .filter(|d| d["severity"] == "unknown")
            .count();
        let error = self.diagnostics.iter().any(|d| d["severity"] == "error");
        let (exit, status) = if self.fault {
            (3, "ERROR")
        } else if error {
            (1, "REJECT")
        } else if unknown > 0 || self.roots == 0 {
            (2, "UNKNOWN")
        } else if self.conditional {
            (2, "CONDITIONAL")
        } else {
            (0, "PASS")
        };
        (
            exit,
            json!({"schema":"core.agent.v1","command":"check","snapshot":snapshot,"status":status,
          "coverage":{"roots":self.roots,"checked":self.checked,"unknown":unknown},
          "diagnostics":self.diagnostics,"pending_l2":self.pending}),
        )
    }
}

struct Function {
    module: String,
    file: String,
    body: syn::ItemFn,
    contract: Option<core_spec::Contract>,
}
#[derive(Default)]
struct Scope {
    // Alias -> canonical Cargo symbol and the source interval of this leaf.
    grouped: BTreeMap<String, (String, Value)>,
    aliases: BTreeMap<String, Vec<String>>,
    locals: BTreeSet<String>,
}
#[derive(Default)]
struct Index {
    target: Option<String>,
    alloc: BTreeMap<String, String>,
    exports: imports::Exports,
    dispatch: dispatch::Dispatch,
    local: local::Local,
    mixed: Option<Value>,
    generated: BTreeSet<String>,
    peripheral: BTreeSet<String>,
    rules: Rules,
    replacements: Option<Value>,
    trial: Option<CallCheck>,
    actions: BTreeMap<String, String>,
    inactive: BTreeSet<String>,
    private_modules: BTreeSet<String>,
    leaves: Vec<(String, String, Value)>,
    scopes: BTreeMap<String, Scope>,
    functions: BTreeMap<String, Function>,
    constants: BTreeMap<String, (String, i128)>,
    units: BTreeMap<String, Unit>,
    records: BTreeMap<String, BTreeMap<String, String>>,
    resources: BTreeMap<String, declarations::Resource>,
    enums: BTreeMap<String, BTreeSet<String>>,
    drops: BTreeMap<String, Function>,
    pending_methods: Vec<members::Pending>,
    impls: Vec<(String, String, syn::ItemImpl)>,
    files: BTreeMap<PathBuf, String>,
    layout: Vec<(String, String)>,
}
pub fn check(
    root: &Path,
    units: Vec<Unit>,
    sources: &BTreeMap<PathBuf, String>,
    prior: &Value,
    rules: Rules,
    report: &mut Report,
) -> Analysis {
    check_with_operations(root, units, sources, prior, rules, None, report)
}

/// Transient, path-local evidence. Neither variant can enter the ledger.
pub enum Advice {
    Inventory(Value),
    /// Strict, ephemeral inventory including unannotated declarations, even after the last root disappears.
    Diff(Value),
    Mixed(Value, Box<Advice>),
    Discover(Value),
    Recheck {
        scope: String,
        offset: usize,
        symbol: String,
        nonzero: Vec<usize>,
    },
}

struct CallCheck {
    scope: String,
    offset: usize,
    symbol: String,
    nonzero: Vec<usize>,
    seen: std::cell::Cell<bool>,
}

/// Only the explicitly negotiated view requests additional call witnesses.
/// The policy never participates in the proof, ledger or reuse decision.
pub fn check_with_operations(
    root: &Path,
    units: Vec<Unit>,
    sources: &BTreeMap<PathBuf, String>,
    prior: &Value,
    rules: Rules,
    advice: Option<Advice>,
    report: &mut Report,
) -> Analysis {
    check_for_build(root, units, sources, prior, (rules, None), advice, report)
}

/// Use the selected, compiled target. No host cfg is substituted for a missing target.
pub fn check_for_build(
    root: &Path,
    units: Vec<Unit>,
    sources: &BTreeMap<PathBuf, String>,
    prior: &Value,
    (rules, target): (Rules, Option<&str>),
    advice: Option<Advice>,
    report: &mut Report,
) -> Analysis {
    if let Some(t) = target {
        if !rules.bare_target(t) || usize::BITS != 64 || !cfg!(target_endian = "little") {
            report.block("UNSUPPORTED_TARGET_LAYOUT");
            return Analysis::default();
        }
    }
    let mut index = Index {
        target: target.map(str::to_owned),
        rules,
        ..Index::default()
    };
    let diff = matches!(advice, Some(Advice::Diff(_))) && rules.supports_v5();
    let advice = match advice {
        Some(Advice::Mixed(rows, inner)) if rules.supports_v4() => {
            index.mixed = Some(rows);
            Some(*inner)
        }
        other => other,
    };
    match advice.filter(|_| rules.supports_v3()) {
        Some(Advice::Inventory(rows)) if rules.supports_v4() => index.mixed = Some(rows),
        Some(Advice::Diff(rows)) if diff => index.mixed = Some(rows),
        Some(Advice::Diff(_) | Advice::Inventory(_) | Advice::Mixed(..)) => {
            report.block("RULES_REQUIRED");
            return Analysis::default();
        }
        Some(Advice::Discover(rows)) => index.replacements = Some(rows),
        Some(Advice::Recheck {
            scope,
            offset,
            symbol,
            nonzero,
        }) => {
            index.trial = Some(CallCheck {
                scope,
                offset,
                symbol,
                nonzero,
                seen: Default::default(),
            })
        }
        None => (),
    }
    for unit in units {
        let module = unit.name.clone();
        let src = unit.src.clone();
        index.units.insert(module.clone(), unit);
        index.file(root, &module, &src, report);
    }
    index.bind_groups(report);
    index.bind_aliases();
    index.bind_constants(root);
    index.validate_declarations(report);
    if rules == Rules::V10 {
        index.bind_methods(report);
    }
    for (name, f) in &index.functions {
        if let Some(c) = &f.contract {
            report.roots += 1;
            for p in &c.pending {
                report.pending.push(format!("{name}: {p}"));
            }
            if !c.no_alloc && !c.no_panic && c.consume.is_empty() {
                report.issue(
                    "UNKNOWN",
                    "UNSUPPORTED_OBLIGATION",
                    name,
                    location(&f.file, f.body.sig.ident.span()),
                    &[],
                );
            }
        }
    }
    if index.mixed.is_some() || rules.supports_v5() {
        index.check_inventory(report);
    }
    if report.roots == 0 && !diff && !(rules == Rules::V10 && index.mixed.is_some()) {
        report.block("NO_ROOTS");
    }
    // Do not traverse a partial or ambiguous symbol index.
    if report
        .diagnostics
        .iter()
        .any(|d| d["severity"] != "warning")
    {
        return Analysis::default();
    }
    if !index.files.iter().all(|(p, d)| sources.get(p) == Some(d)) {
        report.block("UNBOUND_SOURCE");
        return Analysis::default();
    }
    let mut result = index.certify(
        if index.trial.is_some() || index.mixed.is_some() {
            &Value::Null
        } else {
            prior
        },
        report,
    );
    if diff && result.database.is_object() {
        index.diff_inventory(&mut result.database);
    }
    if index.trial.is_some_and(|check| !check.seen.get()) {
        report.block("PREVIEW_SITE_NOT_EXECUTED");
        return Analysis::default();
    }
    result
}

pub fn digest(data: impl AsRef<[u8]>) -> String {
    use sha2::{Digest, Sha256};
    format!("{:x}", Sha256::digest(data))
}
