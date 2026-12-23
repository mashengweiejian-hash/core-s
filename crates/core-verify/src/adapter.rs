//! Portable, dependency-free integration helper for protocol 2. A business
//! adapter supplies only a reset, finite actions, projections and actuals.
//! Keys/events must be ASCII identifiers. No serialization of arbitrary text.
use std::io::{BufRead, Write};
pub type Operation<'a> = (&'a str, &'a [&'a [u64]]);
pub type Delta = (u64, Vec<&'static str>);
pub trait Observation {
    fn json(&self) -> String;
}
impl Observation for u64 {
    fn json(&self) -> String {
        self.to_string()
    }
}
impl Observation for bool {
    fn json(&self) -> String {
        self.to_string()
    }
}
impl<const N: usize> Observation for [u32; N] {
    fn json(&self) -> String {
        format!("{self:?}")
    }
}
impl<const N: usize> Observation for [u64; N] {
    fn json(&self) -> String {
        format!("{self:?}")
    }
}
impl Observation for u8 {
    fn json(&self) -> String {
        self.to_string()
    }
}
impl Observation for u32 {
    fn json(&self) -> String {
        self.to_string()
    }
}
fn key(s: &str) -> String {
    assert!(
        !s.is_empty()
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b':'))
    );
    format!("\"{s}\"")
}
pub fn run<S, V: Observation>(
    field: &str,
    ops: &[Operation],
    reset: impl Fn() -> S,
    observe: impl Fn(&S) -> V,
    step: impl Fn(&mut S, usize, &[u64]) -> u8,
) {
    drive(
        ops,
        &[],
        reset,
        |s| vec![(field, observe(s).json())],
        |s, i, a| (step(s, i, a).into(), vec![]),
    )
}
pub fn drive<'a, S>(
    ops: &[Operation],
    rules: &[&str],
    reset: impl Fn() -> S,
    observe: impl Fn(&S) -> Vec<(&'a str, String)>,
    step: impl Fn(&mut S, usize, &[u64]) -> Delta,
) {
    if !std::env::args().any(|x| x == "--core-verify-v2") {
        return;
    }
    let view = |s: &S| {
        let mut names = std::collections::BTreeSet::new();
        let fields = observe(s)
            .iter()
            .map(|(k, v)| {
                assert!(names.insert(*k), "duplicate observation key");
                assert!(
                    v.bytes()
                        .all(|c| c.is_ascii_digit() || b"[] ,".contains(&c))
                        || matches!(v.as_str(), "true" | "false")
                );
                format!("{}:{v}", key(k))
            })
            .collect::<Vec<_>>();
        format!("{{{}}}", fields.join(","))
    };
    let actions = ops
        .iter()
        .map(|(name, args)| format!(r#"{{"symbol":{},"args":{args:?}}}"#, key(name)))
        .collect::<Vec<_>>()
        .join(",");
    let strings = |names: &[&str]| names.iter().map(|s| key(s)).collect::<Vec<_>>().join(",");
    println!(
        r#"{{"protocol":2,"ops":[{actions}],"invariant":{{"reset":{},"rules":[{}]}}}}"#,
        view(&reset()),
        strings(rules)
    );
    std::io::stdout().flush().unwrap();
    for line in std::io::stdin().lock().lines() {
        let mut state = reset();
        let mut rows = vec![];
        for word in line.unwrap().split(';') {
            let mut args = word.split_whitespace();
            let op = args.next().unwrap().parse::<usize>().unwrap();
            let args = args.map(|a| a.parse().unwrap()).collect::<Vec<_>>();
            let before = view(&state);
            let (code, events) = step(&mut state, op, &args);
            let after = view(&state);
            rows.push(format!(r#"{{"op":{op},"args":{args:?},"before":{before},"after":{after},"actual":{{"code":{code}}},"events":[{}]}}"#,strings(&events)));
        }
        println!("[{}]", rows.join(","));
        std::io::stdout().flush().unwrap();
    }
}
