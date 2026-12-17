mod commands;
use std::io::{self, BufRead};
fn main() -> Result<(), String> {
    let replay = match std::env::args().nth(1).as_deref() {
        Some("replay") => true,
        Some("run") | None => false,
        _ => return Err("expected run or replay".into()),
    };
    let mut q = queue::state::new();
    for (n, line) in io::stdin().lock().lines().enumerate() {
        commands::execute(&mut q, &line.map_err(|e| e.to_string())?, replay)
            .map_err(|e| format!("line {} {e}", n + 1))?;
    }
    if replay {
        println!("{:?}", queue::history::snapshot(&q));
    }
    Ok(())
}
