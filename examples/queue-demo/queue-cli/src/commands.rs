use queue::{dispatch, history, state::Queue};
fn number(s: &str) -> Result<u8, String> {
    s.parse().map_err(|_| "expected an unsigned byte".into())
}
pub fn execute(q: &mut Queue, line: &str, replay: bool) -> Result<(), String> {
    let mut words = line.split_whitespace();
    let op = words.next().ok_or("missing operation")?;
    if !matches!(op, "claim" | "ack" | "cancel" | "expire") {
        return Err("unknown operation".into());
    }
    let data: Vec<u8> = words.map(number).collect::<Result<_, _>>()?;
    if replay {
        if data.len() != 15
            || !history::replay(
                q,
                op,
                data[0],
                data[1],
                data[2],
                data[3..6].try_into().unwrap(),
                data[6..].try_into().unwrap(),
            )
        {
            return Err("event mismatch".into());
        }
    } else {
        let (id, arg) = match data.as_slice() {
            [d] if op == "claim" => (0, *d),
            [i, v] if op != "claim" && matches!(i, 1 | 2) => (*i, *v),
            _ => return Err("claim deadline | ack/cancel id version | expire id now".into()),
        };
        let e = dispatch::apply(q, op, id, arg);
        print!("{op} {} {arg} {}", e.job, e.code);
        for x in history::events(&e).into_iter().chain(history::snapshot(q)) {
            print!(" {x}");
        }
        println!();
    }
    Ok(())
}
