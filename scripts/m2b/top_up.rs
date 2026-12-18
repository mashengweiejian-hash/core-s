//! Installed as the standalone core_verify target of a temporary credit copy.
use std::io::{self, BufRead, Write};
use wallet::{__CORE_ENTRY_top_up as TOP, snapshot};

const MAX: u32 = u32::MAX;
const DOMAIN: [u32; 6] = [0, 1, 2, MAX / 2, MAX - 1, MAX];

// An independent transaction on wide snapshot values. Never call amount
// helpers or read the private representation.
fn expected(before: [u32; 4], delta: u32) -> (u8, [u32; 4], &'static str) {
    let [limit, left, held, rev] = before.map(u64::from);
    assert!(held <= left && left <= limit);
    let d = u64::from(delta);
    let max = u64::from(MAX);
    if limit + d > max {
        return (5, before, "limit");
    }
    // Unreachable at the public boundary: left <= limit.
    assert!(left + d <= max);
    if rev + 1 > max {
        return (5, before, "revision");
    }
    let after = [limit + d, left + d, held, rev + 1].map(|n| u32::try_from(n).unwrap());
    (0, after, "ok")
}

fn compare(a: &mut wallet::Account, d: u32) -> &'static str {
    let before = snapshot(a);
    let (code, want, cause) = expected(before, d);
    let actual = (TOP.2)(a, d).err().unwrap_or(0);
    assert_eq!((actual, snapshot(a)), (code, want));
    cause
}

fn reference() {
    let mut counts = [0; 3];
    for limit in DOMAIN {
        for d in DOMAIN {
            for mode in 0..3 {
                let mut a = wallet::open(limit);
                if mode != 0 {
                    if limit == 0 {
                        continue;
                    }
                    wallet::reserve(&mut a, 0, 1).unwrap();
                    if mode == 2 {
                        wallet::commit(&mut a, 1, 1).unwrap();
                    }
                }
                match compare(&mut a, d) {
                    "ok" => counts[0] += 1,
                    "limit" => counts[1] += 1,
                    _ => unreachable!(),
                }
            }
        }
    }
    // Reach MAX via the public API without patching private state.
    let mut a = wallet::open(0);
    for _ in 0..MAX {
        wallet::top_up(&mut a, 0).unwrap();
    }
    assert_eq!(snapshot(&a), [0, 0, 0, MAX]);
    for d in DOMAIN {
        assert_eq!(compare(&mut a, d), "revision");
        counts[2] += 1;
    }
    println!("top_up public limit/held/committed + revision via {MAX} zero deltas: {counts:?}");
}

fn run(line: &str) -> String {
    let mut a = wallet::open(0);
    let mut model = [0; 4];
    let mut rows = vec![];
    for word in line.split(';') {
        let d = word.strip_prefix("0 ").unwrap().parse::<u32>().unwrap();
        let before = snapshot(&a);
        let actual = (TOP.2)(&mut a, d).err().unwrap_or(0);
        let after = snapshot(&a);
        let (code, want, _) = expected(model, d);
        model = want;
        rows.push(format!(r#"{{"op":0,"before":{{"account":{before:?}}},"after":{{"account":{after:?}}},"actual":{{"code":{actual},"account":{after:?}}},"expected":{{"code":{code},"account":{want:?}}}}}"#));
    }
    format!("[{}]", rows.join(","))
}

fn main() {
    if std::env::args().any(|s| s == "--wide-reference") {
        reference();
    } else if std::env::args().any(|s| s == "--core-verify-v1") {
        println!(
            r#"{{"protocol":1,"ops":[{{"symbol":"{}","args":[{DOMAIN:?}]}}]}}"#,
            TOP.1
        );
        io::stdout().flush().unwrap();
        for line in io::stdin().lock().lines() {
            println!("{}", run(&line.unwrap()));
            io::stdout().flush().unwrap();
        }
    } else {
        assert_eq!(compare(&mut wallet::open(0), MAX), "ok");
    }
}
