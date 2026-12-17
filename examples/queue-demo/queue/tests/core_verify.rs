//! A standard harness=false Cargo integration target. No verdicts on the wire.
#[path = "support/reference.rs"]
mod reference;
use queue::{dispatch, history, state};
use std::io::{self, BufRead, Write};
const SPEC: &str = r#"{"protocol":1,"ops":[{"symbol":"queue::claim","args":[[1,2]]},{"symbol":"queue::ack","args":[[1,2],[0,1,2]]},{"symbol":"queue::cancel","args":[[1,2],[0,1,2]]},{"symbol":"queue::expire","args":[[1,2],[0,2]]}]}"#;
const OPS: [&str; 4] = ["claim", "ack", "cancel", "expire"];

fn observe(s: &[u8; 9], id: u8) -> String {
    let k = usize::from(id - 1) * 4;
    format!(
        r#"{{"slot":{{"id":{},"phase":{},"version":{},"deadline":{}}},"bank":{{"owner":{}}}}}"#,
        s[k],
        s[k + 1],
        s[k + 2],
        s[k + 3],
        s[8]
    )
}

fn run(line: &str, assertions: bool) -> String {
    let mut q = state::new();
    let mut model = reference::Model::start();
    let mut rows = Vec::new();
    for cmd in line.split(';') {
        let args = cmd
            .split_whitespace()
            .map(|s| s.parse::<u8>().unwrap())
            .collect::<Vec<_>>();
        let op = usize::from(args[0]);
        let (job, arg) = if op == 0 {
            (0, args[1])
        } else {
            (args[1], args[2])
        };
        let before = history::snapshot(&q);
        let e = dispatch::apply(&mut q, OPS[op], job, arg);
        let after = history::snapshot(&q);
        let events = history::events(&e);
        let (want, status, log, state) = model.step(op, job, arg);
        if assertions {
            assert_eq!((e.job, e.code, events, after), (want, status, log, state));
        }
        rows.push(format!(
            concat!(
                r#"{{"op":{},"before":{},"after":{},"#,
                r#""actual":{{"code":{},"job":{},"events":{:?},"state":{:?}}},"#,
                r#""expected":{{"code":{},"job":{},"events":{:?},"state":{:?}}}}}"#
            ),
            op,
            observe(&before, e.job),
            observe(&after, e.job),
            e.code,
            e.job,
            events,
            after,
            status,
            want,
            log,
            state
        ));
    }
    format!("[{}]", rows.join(","))
}
fn main() {
    if !std::env::args().any(|x| x == "--core-verify-v1") {
        for line in [
            "0 2;2 1 0;2 1 1;0 1;1 2 2;1 2 2",
            "0 2;0 1;3 1 0;3 1 2;0 1;2 2 2",
            "0 1;1 1 1;1 1 1;2 1 1",
        ] {
            run(line, true);
        }
        return;
    }
    let mut out = io::BufWriter::new(io::stdout().lock());
    writeln!(out, "{SPEC}").unwrap();
    out.flush().unwrap();
    for line in io::stdin().lock().lines() {
        writeln!(out, "{}", run(&line.unwrap(), false)).unwrap();
        out.flush().unwrap();
    }
}
