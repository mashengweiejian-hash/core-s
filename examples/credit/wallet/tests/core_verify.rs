//! Model by signed postings, with no calls into production calculations.
use std::io::{self, BufRead, Write};
use wallet::{
    __CORE_ENTRY_cancel as VOID, __CORE_ENTRY_commit as PAY, __CORE_ENTRY_post as POST,
    __CORE_ENTRY_reserve as HOLD,
};

#[derive(Default)]
struct Book {
    journal: Vec<(i64, i64)>,
}
impl Book {
    fn view(&self) -> [i64; 4] {
        let (free, held) = self
            .journal
            .iter()
            .fold((3, 0), |(a, b), (x, y)| (a + x, b + y));
        assert!(free >= 0 && held >= 0 && free + held <= 3);
        [3, free + held, held, self.journal.len() as i64]
    }
    fn apply(&mut self, op: u32, revision: u32, n: i64) -> u8 {
        let [_, unused, held, current] = self.view();
        if i64::from(revision) != current {
            return 1;
        }
        match op {
            0 | 3 if held > 0 => return 3,
            0 | 3 if n > unused => return 4,
            0 => self.journal.push((-n, n)),
            1 if n > held => return 4,
            1 => self.journal.push((0, -n)),
            2 if held == 0 => return 3,
            2 => self.journal.push((held, -held)),
            // Fixed hold of two, variable charge. Reject before writing either leg.
            3 if n > 2 || unused < 2 => return 4,
            3 => {
                self.journal.push((-2, 2));
                self.journal.push((0, -n));
            }
            _ => unreachable!(),
        }
        0
    }
}
fn run(line: &str) -> String {
    let mut state = wallet::open(3);
    let mut book = Book::default();
    let mut rows = Vec::new();
    for word in line.split(';') {
        let mut a = word.split_whitespace().map(|x| x.parse::<u32>().unwrap());
        let op = a.next().unwrap();
        let rev = a.next().unwrap();
        let n = a.next().unwrap_or(0);
        let before = wallet::snapshot(&state);
        let outcome = match op {
            0 => (HOLD.2)(&mut state, rev, n),
            1 => (PAY.2)(&mut state, rev, n),
            2 => (VOID.2)(&mut state, rev),
            3 => (POST.2)(&mut state, rev, 2, n),
            _ => unreachable!(),
        };
        let actual = outcome.err().unwrap_or(0);
        let expected = book.apply(op, rev, i64::from(n));
        let after = wallet::snapshot(&state);
        let want = book.view();
        rows.push(format!(r#"{{"op":{op},"before":{{"account":{before:?}}},"after":{{"account":{after:?}}},"actual":{{"code":{actual},"account":{after:?}}},"expected":{{"code":{expected},"account":{want:?}}}}}"#));
    }
    format!("[{}]", rows.join(","))
}
fn main() {
    if !std::env::args().any(|x| x == "--core-verify-v1") {
        assert!(run("0 0 2;1 1 1;2 2").contains("[3, 2, 0, 3]"));
        return;
    }
    println!(
        r#"{{"protocol":1,"ops":[{{"symbol":"{}","args":[[0,1],[1,2,4]]}},{{"symbol":"{}","args":[[1,2],[1,2]]}},{{"symbol":"{}","args":[[0,1,2]]}},{{"symbol":"{}","args":[[0,1],[1,3]]}}]}}"#,
        HOLD.1, PAY.1, VOID.1, POST.1
    );
    io::stdout().flush().unwrap();
    for line in io::stdin().lock().lines() {
        println!("{}", run(&line.unwrap()));
        io::stdout().flush().unwrap();
    }
}
