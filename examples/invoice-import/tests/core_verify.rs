use invoice_import::ledger::{__CORE_ENTRY_debit_invoice as DEBIT, Balance};
use std::io::{self, BufRead, Write};
fn run(actions: &str) -> String {
    let mut balance = Balance { cents: 3 };
    let mut used = 0u64;
    let mut rows = vec![];
    for input in actions.split(';') {
        let n: u32 = input.strip_prefix("0 ").unwrap().parse().unwrap();
        let before = balance.cents;
        let code = (DEBIT.2)(&mut balance, n).err().unwrap_or(0);
        let after = balance.cents;
        let want = if used + u64::from(n) <= 3 {
            used += u64::from(n);
            0
        } else {
            1
        };
        let left = 3 - used;
        rows.push(format!(r#"{{"op":0,"before":{{"balance":{before}}},"after":{{"balance":{after}}},"actual":{{"code":{code},"left":{after}}},"expected":{{"code":{want},"left":{left}}}}}"#));
    }
    format!("[{}]", rows.join(","))
}
fn main() {
    if !std::env::args().any(|x| x == "--core-verify-v1") {
        let mut m = Balance { cents: 3 };
        assert_eq!((DEBIT.2)(&mut m, 2), Ok(()));
        assert_eq!((DEBIT.2)(&mut m, 2), Err(1));
        assert_eq!(m.cents, 1);
        return;
    }
    println!(
        r#"{{"protocol":1,"ops":[{{"symbol":"{}","args":[[0,1,2,4,4294967295]]}}]}}"#,
        DEBIT.1
    );
    io::stdout().flush().unwrap();
    for line in io::stdin().lock().lines() {
        println!("{}", run(&line.unwrap()));
        io::stdout().flush().unwrap();
    }
}
