//! Two FIFO jobs, one worker. A cancellation also needs a short-lived guard.
pub mod dispatch;
pub mod history;
pub mod state;
use crate::state::Slot;
use permit::pool::Journal;
use permit::pool::Pool;
use permit::Guard;

#[core_contracts::contract(
    no_alloc,
    no_panic,
    ensures(on_err, unchanged(slot)),
    ensures(on_err, unchanged(bank))
)]
pub fn claim(slot: &mut Slot, bank: &mut Pool, log: &mut Journal, deadline: u8) -> Result<(), u8> {
    if slot.state != state::PENDING {
        return Err(1);
    }
    permit::pool::take(bank, slot.id, log)?;
    slot.state = state::HELD;
    slot.version = slot.id;
    slot.deadline = deadline;
    Ok(())
}

#[core_contracts::contract(
    no_alloc,
    no_panic,
    ensures(on_err, unchanged(slot)),
    ensures(on_err, unchanged(bank))
)]
pub fn ack(slot: &mut Slot, bank: &mut Pool, log: &mut Journal, version: u8) -> Result<(), u8> {
    if slot.state != state::HELD {
        return Err(1);
    }
    if slot.version != version {
        return Err(2);
    }
    permit::pool::release(bank, slot.id, log)?;
    slot.state = state::DONE;
    Ok(())
}

#[core_contracts::contract(
    no_alloc,
    no_panic,
    must_consume(guard),
    ensures(on_err, unchanged(slot)),
    ensures(on_err, unchanged(bank))
)]
pub fn cancel(
    slot: &mut Slot,
    bank: &mut Pool,
    log: &mut Journal,
    version: u8,
    guard: Guard,
) -> Result<(), u8> {
    if slot.state != state::HELD {
        permit::restore(guard, log);
        return Err(1);
    }
    if slot.version != version {
        permit::restore(guard, log);
        return Err(2);
    }
    permit::restore(guard, log);
    permit::pool::release(bank, slot.id, log)?;
    slot.state = state::RETURNED;
    Ok(())
}

#[core_contracts::contract(
    no_alloc,
    no_panic,
    ensures(on_err, unchanged(slot)),
    ensures(on_err, unchanged(bank))
)]
pub fn expire(slot: &mut Slot, bank: &mut Pool, log: &mut Journal, now: u8) -> Result<(), u8> {
    if slot.state != state::HELD {
        return Err(1);
    }
    if now < slot.deadline {
        return Err(4);
    }
    permit::pool::release(bank, slot.id, log)?;
    slot.state = state::RETURNED;
    Ok(())
}
