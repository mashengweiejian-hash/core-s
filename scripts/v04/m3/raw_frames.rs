// Public test template. The harness supplies SUBJECT, DOMAIN, FIELD_NAME,
// FAULT and real reset/read/apply functions. No adapter::drive on this path.
use std::io::{self, BufRead, Write};

fn main() {
    let invariant = std::env::args().any(|x| x == "--core-verify-v2");
    let protocol = if invariant { 2 } else { 1 };
    let header =
        format!(r#"{{"protocol":{protocol},"ops":[{{"symbol":"{SUBJECT}","args":[{DOMAIN}]}}]"#);
    let mut header = if invariant {
        format!(r#"{header},"invariant":{{"reset":{{"{FIELD_NAME}":3}},"rules":[]}}}}"#)
    } else {
        format!("{header}}}")
    };
    if FAULT == "header" {
        header = header.replacen(r#""protocol":"#, r#""protocol":1,"protocol":"#, 1);
    }
    if FAULT == "nested" {
        header = header.replacen(r#""args":"#, r#""\u0061rgs":[],"args":"#, 1);
    }
    if FAULT == "reset" {
        header = header.replace(r#""meter":3"#, r#""meter":3,"meter":3"#);
    }
    println!("{header}");
    io::stdout().flush().unwrap();
    for (line_no, line) in io::stdin().lock().lines().enumerate() {
        let mut state = reset();
        let mut budget = 3_u64;
        let mut rows = vec![];
        for word in line.unwrap().split(';') {
            let n = word.strip_prefix("0 ").unwrap().parse::<u64>().unwrap();
            let before = read(&state);
            let code = apply(&mut state, n);
            let after = read(&state);
            let observed = format!(r#""{FIELD_NAME}":{after}"#);
            let post = match FAULT {
                "late" if line_no == 1 => format!("{observed},{observed}"),
                "hide" if code == 1 && before == 3 && after == 0 => {
                    format!(r#"{observed},"meter":3"#)
                }
                "reverse" if code == 1 && before == 3 && after == 0 => {
                    format!(r#""meter":3,{observed}"#)
                }
                "escape" if code == 1 && before == 3 && after == 0 => {
                    format!(r#"{observed},"\u006deter":3"#)
                }
                "replay" if code == 9 => format!("{observed},{observed}"),
                _ => observed,
            };
            let actual = if FAULT == "actual" {
                format!(r#""code":1,"code":{code}"#)
            } else {
                format!(r#""code":{code}"#)
            };
            let tail = if invariant {
                format!(r#""args":[{n}],"events":[]"#)
            } else {
                let want = if n <= budget {
                    budget -= n;
                    0
                } else {
                    1
                };
                format!(r#""expected":{{"code":{want}}}"#)
            };
            rows.push(format!(
                r#"{{"op":0,"before":{{"{FIELD_NAME}":{before}}},"after":{{{post}}},"actual":{{{actual}}},{tail}}}"#
            ));
        }
        println!("[{}]", rows.join(","));
        io::stdout().flush().unwrap();
    }
}
