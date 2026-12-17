//! Each row is one real lease transaction. Expected close order is a protocol constant.
use std::io::{self, BufRead, Write};
use transfer::__CORE_ENTRY_admit as ADMIT;
fn run(line: &str) -> String {
    let mut s = transfer::new_session(2, 3);
    let mut approved = 0;
    let mut rows = Vec::new();
    for word in line.split(';') {
        let key: u8 = word.strip_prefix("0 ").unwrap().parse().unwrap();
        let (bytes, cancel): (&[u8], bool) = match key {
            0 => (b"ok", false),
            1 => (b"x", true),
            2 => (b"x\0", false),
            3 => (b"wide", false),
            _ => unreachable!(),
        };
        let before = [
            s.limits.frames as usize,
            s.limits.size,
            s.progress.accepted as usize,
        ];
        let mut plan = leases::fresh();
        let actual = (ADMIT.2)(
            &mut s,
            &mut plan,
            leases::borrow_file(),
            leases::borrow_link(),
            bytes,
            cancel,
        )
        .err()
        .unwrap_or(0);
        let expected = match key {
            1 => 1,
            2 => 3,
            3 => 2,
            _ if approved == 2 => 6,
            _ => {
                approved += 1;
                0
            }
        };
        let after = [
            s.limits.frames as usize,
            s.limits.size,
            s.progress.accepted as usize,
        ];
        let release = [plan.first, plan.second, plan.extra];
        rows.push(format!(r#"{{"op":0,"before":{{"session":{before:?}}},"after":{{"session":{after:?}}},"actual":{{"code":{actual},"session":{after:?},"release":{release:?}}},"expected":{{"code":{expected},"session":[2,3,{approved}],"release":[1,2,0]}}}}"#));
    }
    format!("[{}]", rows.join(","))
}
fn main() {
    if !std::env::args().any(|x| x == "--core-verify-v1") {
        assert!(run("0 0;0 1").contains("[1, 2, 0]"));
        return;
    }
    println!(
        r#"{{"protocol":1,"ops":[{{"symbol":"{}","args":[[0,1,2,3]]}}]}}"#,
        ADMIT.1
    );
    io::stdout().flush().unwrap();
    for line in io::stdin().lock().lines() {
        println!("{}", run(&line.unwrap()));
        io::stdout().flush().unwrap();
    }
}
