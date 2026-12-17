use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
use std::io::{self, BufRead, Write};
fn run(actions: &str) -> String {
    let mut meter = Meter { remaining: 3 };
    let mut used = 0u16;
    let mut rows = vec![];
    for input in actions.split(';') {
        let n: u8 = input.strip_prefix("0 ").unwrap().parse().unwrap();
        let before = meter.remaining;
        let code = (SPEND.2)(&mut meter, n).err().unwrap_or(0);
        let after = meter.remaining;
        let want = if used + u16::from(n) <= 3 {
            used += u16::from(n);
            0
        } else {
            1
        };
        let left = 3 - used;
        rows.push(format!(r#"{{"op":0,"before":{{"meter":{before}}},"after":{{"meter":{after}}},"actual":{{"code":{code},"left":{after}}},"expected":{{"code":{want},"left":{left}}}}}"#));
    }
    format!("[{}]", rows.join(","))
}
fn main() {
    if !std::env::args().any(|x| x == "--core-verify-v1") {
        let mut m = Meter { remaining: 3 };
        assert_eq!((SPEND.2)(&mut m, 2), Ok(()));
        assert_eq!((SPEND.2)(&mut m, 2), Err(1));
        assert_eq!(m.remaining, 1);
        return;
    }
    println!(
        r#"{{"protocol":1,"ops":[{{"symbol":"{}","args":[[0,1,2,4]]}}]}}"#,
        SPEND.1
    );
    io::stdout().flush().unwrap();
    for line in io::stdin().lock().lines() {
        println!("{}", run(&line.unwrap()));
        io::stdout().flush().unwrap();
    }
}
