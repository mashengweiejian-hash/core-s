//! A cancellation temporarily borrows permit 3, independently of the job lease.
pub mod pool;
use crate::pool::Journal;

enum Phase {
    Held,
    Returned,
}

#[core_contracts::contract(resource(state = phase, initial = Held, terminal(Returned)))]
pub struct Guard {
    phase: Phase,
}

pub fn reserve(log: &mut Journal) -> Guard {
    pool::record(log, 13);
    Guard { phase: Phase::Held }
}

#[core_contracts::contract(no_alloc, no_panic, must_consume(guard))]
pub fn restore(mut guard: Guard, log: &mut Journal) {
    guard.phase = Phase::Returned;
    pool::record(log, 23);
    let _returned = guard;
}
