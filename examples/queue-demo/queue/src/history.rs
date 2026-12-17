use crate::dispatch::Event;
use crate::state::Queue;
pub fn snapshot(q: &Queue) -> [u8; 9] {
    [
        q.first.id,
        q.first.state,
        q.first.version,
        q.first.deadline,
        q.second.id,
        q.second.state,
        q.second.version,
        q.second.deadline,
        q.bank.owner,
    ]
}
pub fn events(e: &Event) -> [u8; 3] {
    [e.journal.first, e.journal.prior, e.journal.last]
}
pub fn replay(
    q: &mut Queue,
    op: &str,
    job: u8,
    arg: u8,
    code: u8,
    log: [u8; 3],
    after: [u8; 9],
) -> bool {
    let event = crate::dispatch::apply(q, op, job, arg);
    event.job == job && event.code == code && events(&event) == log && snapshot(q) == after
}
