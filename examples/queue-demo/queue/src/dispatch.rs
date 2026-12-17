use crate::state::Queue;
use permit::pool::Journal;
pub struct Event {
    pub job: u8,
    pub code: u8,
    pub journal: Journal,
}
pub fn apply(q: &mut Queue, op: &str, job: u8, arg: u8) -> Event {
    let mut log = Journal {
        first: 0,
        prior: 0,
        last: 0,
    };
    let id = if op == "claim" {
        if q.first.state == crate::state::PENDING {
            1
        } else {
            2
        }
    } else {
        job
    };
    if id != 1 && id != 2 {
        return Event {
            job: id,
            code: 1,
            journal: log,
        };
    }
    let slot = if id == 1 { &mut q.first } else { &mut q.second };
    let result = match op {
        "claim" => crate::claim(slot, &mut q.bank, &mut log, arg),
        "ack" => crate::ack(slot, &mut q.bank, &mut log, arg),
        "cancel" => {
            let token = permit::reserve(&mut log);
            crate::cancel(slot, &mut q.bank, &mut log, arg, token)
        }
        "expire" => crate::expire(slot, &mut q.bank, &mut log, arg),
        _ => Err(1),
    };
    Event {
        job: id,
        code: result.err().unwrap_or(0),
        journal: log,
    }
}
