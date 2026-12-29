//! Demand-driven disjoint paths. A split restarts the root with one more
//! decision. No two paths contribute parts of the same proof.
use super::*;
use syn::{spanned::Spanned, Expr, Type};
mod aggregates;
mod boxed;
mod buffers;
mod calls;
mod environment;
mod external;
mod macros;
mod nominal;
mod sequences;
mod specialize;
mod text;
pub(super) use calls::plain_sum;
mod closed;
mod control;
mod difference;
mod fixed;
pub(crate) mod floats;
mod fold;
mod guards;
mod iterators;
mod loops;
mod numbers;
mod ownership;
mod patterns;
mod propagation;
mod records;
mod sums;
mod values;
mod variants;
mod windows;
mod witness;
mod words;
use iterators::Kind;
use numbers::Num;
use ownership::Object;

#[derive(Clone, Debug, PartialEq)]
enum Val {
    Unit,
    Tainted,
    Vector,
    // Stable owned places, reborrows and versioned projections (v0.6 only).
    Sequence(usize, bool),
    View(usize, usize),
    Window(usize, usize, Box<(Num, Num)>),
    Item(usize, usize, Num),
    Boxed(usize),
    BoxLoan(usize),
    Char(Option<char>, usize),
    StrArg(String),
    // Equality witnesses for release-only environment values. The pair
    // exists only while matching two standard Unicode reads.
    Env(environment::Content),
    EnvPair(Box<[Val; 2]>),
    // Only v0.6 creates these handles. A loan does not own cleanup.
    Data(usize),
    Loan(usize),
    Inert,
    Uninit,
    Bool(bool),
    Int(Num),
    Float(floats::Float),
    Slice(String, iterators::Kind),
    Plain(String, BTreeMap<String, Val>),
    Bytes(usize),
    Fixed(Vec<Val>),
    Tuple(Vec<Val>),
    Wide(Box<words::Wide>),
    Text(Option<String>),
    Words(text::Iter),
    Cursor(usize),
    Indexed(Box<(Num, Val)>),
    Tag(String, String),
    Own(usize),
    Guard(usize),
    Ref(usize),
    Record(records::Place),
    Moved,
    Sum(&'static str, Box<Val>),
}
impl Val {
    fn sum(tag: &'static str, payload: Val) -> Self {
        Self::Sum(tag, Box::new(payload))
    }
    fn label(&self) -> &str {
        match self {
            Self::Sum(k, _) => k,
            _ => "normal",
        }
    }
    fn id(&self) -> Option<usize> {
        match self {
            Self::Own(id) | Self::Ref(id) => Some(*id),
            _ => None,
        }
    }
}
enum Signal {
    Fork(usize),
    Return(Val),
    Break,
    Continue,
    Stop(&'static str, &'static str, Span),
}
impl Signal {
    fn exits_scope(&self) -> bool {
        matches!(self, Self::Return(_) | Self::Break | Self::Continue)
    }
}
type Run<T = Val> = Result<T, Signal>;
fn unknown<T>(span: Span, reason: &'static str) -> Run<T> {
    Err(Signal::Stop("UNKNOWN", reason, span))
}
struct PartialIssue {
    code: &'static str,
    reason: &'static str,
    at: Value,
    path: Vec<String>,
}
#[derive(Default)]
struct Frame {
    locals: Vec<(String, Val)>,
    domain: difference::Domain,
    environment: environment::Environment,
    wide_bounds: BTreeMap<String, (u128, u128)>,
    float_bounds: BTreeMap<String, Option<(i64, i64)>>,
    trace: Vec<String>,
    stack: Vec<String>,
    choices: Vec<usize>,
    used: usize,
    budget: usize,
    objects: Vec<Object>,
    guards: Vec<guards::Ticket>,
    guarded_read: Option<records::GuardedRead>,
    data: Vec<aggregates::Aggregate>,
    projected_rows: BTreeSet<usize>,
    cursors: Vec<iterators::Cursor>,
    sequences: Vec<sequences::Sequence>,
    boxes: Vec<boxed::Cell>,
    temps: Vec<Val>,
    records: Vec<records::Record>,
    projected: bool,
    approximate: bool,
    partial: Vec<PartialIssue>,
    instances: BTreeMap<String, proof::Instance>,
    checked: BTreeSet<String>,
    sites: BTreeMap<String, Value>,
    callers: Vec<Value>,
    external_calls: usize,
    edges: BTreeSet<(String, String)>,
    depth: usize,
    no_alloc: bool,
    no_panic: bool,
    owner_floor: usize,
    file: String,
    insertion: Option<(Span, &'static str)>,
    witness: Option<Value>,
    terminals: BTreeMap<String, String>,
}

struct Machine<'a> {
    program: &'a Index,
    s: Frame,
}

impl Index {
    pub(super) fn analyze_root(&self, root: &str, report: &mut Report) -> proof::Evidence {
        let f = &self.functions[root];
        let c = f.contract.as_ref().expect("root contract");
        let mut evidence = proof::Evidence::default();
        let mut todo = vec![Vec::new()];
        let mut work = 0;
        let multi = self.rules.supports_v5();
        let begin = report.diagnostics.len();
        let mut first_unknown = None;
        let mut nested = false;
        let mut projected = false;
        while let Some(choices) = todo.pop() {
            work += 1;
            let mut m = Machine {
                program: self,
                s: Frame {
                    choices,
                    budget: 16384,
                    no_alloc: c.no_alloc,
                    no_panic: c.no_panic,
                    file: f.file.clone(),
                    ..Frame::default()
                },
            };
            let result = if work > 16384 {
                unknown(f.body.sig.span(), "PATH_LIMIT")
            } else {
                m.invoke(root, f, None)
            };
            evidence.instances.append(&mut m.s.instances);
            let result = if evidence.instances.len() > 32 {
                unknown(f.body.sig.span(), "GENERIC_INSTANCE_LIMIT")
            } else {
                result
            };
            evidence.visited.append(&mut m.s.checked);
            evidence.sites.append(&mut m.s.sites);
            evidence.edges.append(&mut m.s.edges);
            evidence.depth = evidence.depth.max(m.s.depth);
            evidence.steps = evidence.steps.max(16384 - m.s.budget);
            for d in m.s.partial {
                report.issue(d.code, d.reason, root, d.at, &d.path);
            }
            match result {
                Ok(v) => {
                    if self.rules.supports_v3() {
                        nested |= m.s.records.iter().any(|r| r.nested());
                        projected |= m.s.projected;
                    }
                    evidence.exits.insert(v.label().to_owned());
                    for (arg, state) in m.s.terminals {
                        evidence.terminals.entry(arg).or_default().insert(state);
                    }
                }
                Err(Signal::Fork(n)) => {
                    for v in (0..n).rev() {
                        let mut path = m.s.choices.clone();
                        path.push(v);
                        todo.push(path)
                    }
                }
                Err(Signal::Stop(code, why, span)) => {
                    let (code, why) = if m.s.approximate && code != "UNKNOWN" {
                        ("UNKNOWN", "UNPROVEN_REACHABILITY")
                    } else {
                        (code, why)
                    };
                    let location = location(&m.s.file, span);
                    let mut path = m.s.stack;
                    path.extend(m.s.trace);
                    if code == "UNKNOWN" {
                        if multi {
                            report.issue(code, why, root, location, &path);
                        } else {
                            first_unknown.get_or_insert((why, location, path));
                        }
                        if work > 16384 {
                            break;
                        }
                    } else {
                        report.issue(code, why, root, location, &path);
                        if (code == "MUST_EXIT" && self.rules.supports_v2())
                            || (matches!(code, "ALLOC" | "PANIC") && self.replacements.is_some())
                        {
                            report.diagnostics.last_mut().unwrap()["_witness"] =
                                m.s.witness.unwrap_or_default();
                        }
                        first_unknown = None;
                        // Finish exploring pending branches for the per-root dependency union.
                        if !multi && self.mixed.is_none() {
                            break;
                        }
                    }
                }
                Err(Signal::Return(_) | Signal::Break | Signal::Continue) => {
                    report.block("UNHANDLED_EXIT");
                    break;
                }
            }
        }
        if multi {
            // Restarts may encounter the same operation repeatedly. Retain the
            // first witness per site, with confirmed failures before gaps.
            let mut seen = BTreeSet::new();
            let mut issues = report.diagnostics.split_off(begin);
            issues.retain(|d| {
                seen.insert((
                    d["code"].to_string(),
                    d["reason"].to_string(),
                    d["span"].to_string(),
                ))
            });
            issues.sort_by_key(|d| d["code"] == "UNKNOWN");
            report.diagnostics.append(&mut issues);
        }
        if nested
            && !projected
            && first_unknown.is_none()
            && !report.diagnostics.iter().any(|d| d["symbol"] == root)
        {
            report.issue(
                "UNKNOWN",
                "RECORD_FIELD",
                root,
                location(&f.file, f.body.block.brace_token.span.close()),
                &[root.to_owned()],
            );
        }
        if let Some((why, at, path)) = first_unknown {
            report.issue("UNKNOWN", why, root, at, &path);
        }
        evidence
    }
}

impl Machine<'_> {
    fn choose(&mut self, n: usize) -> Run<usize> {
        if n == 0 || self.s.used >= 96 {
            return unknown(Span::call_site(), "DOMAIN_LIMIT");
        }
        if n == 1 {
            return Ok(0);
        }
        if let Some(&i) = self.s.choices.get(self.s.used) {
            self.s.used += 1;
            Ok(i)
        } else {
            Err(Signal::Fork(n))
        }
    }
    fn uncertain(&mut self, key: &str) -> Run<bool> {
        self.s.approximate = true;
        self.flag(key)
    }
    fn flag(&mut self, key: &str) -> Run<bool> {
        let b = self.choose(2)? != 0;
        self.s.trace.push(format!("{key}={b}"));
        Ok(b)
    }
    fn local(&self, key: &str) -> Option<usize> {
        self.s
            .locals
            .iter()
            .enumerate()
            .skip(self.s.owner_floor)
            .rev()
            .find(|(_, v)| v.0 == key)
            .map(|(i, _)| i)
    }
    fn tick(&mut self, span: Span) -> Run<()> {
        if self.s.budget == 0 {
            return unknown(span, "EXPRESSION_LIMIT");
        }
        self.s.budget -= 1;
        Ok(())
    }
    fn panic_risk<T>(&self, at: Span, why: &'static str) -> Run<T> {
        // A panic with a live resource and no destructor leaves a concrete
        // unpaid obligation. Do not infer what a custom Drop would do during
        // unwinding. Approximate paths are still demoted by analyze_root.
        let unpaid = self.s.objects.iter().any(|o| {
            !o.finished
                && (!self.program.rules.supports_v6() || !self.program.drops.contains_key(&o.ty))
        });
        if self.s.no_panic || unpaid || self.s.guards.iter().any(|t| t.live) {
            return Err(Signal::Stop("PANIC", why, at));
        }
        unknown(at, "UNMODELED_UNWIND")
    }
    fn boolean(&mut self, f: &Function, e: &Expr) -> Run<bool> {
        if let Val::Bool(b) = self.eval(f, e)? {
            Ok(b)
        } else {
            unknown(e.span(), "NON_BOOLEAN")
        }
    }
}
