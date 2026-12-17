//! Single worker permit with an identity per job. 1x = take x, 2x = return x.
pub struct Pool {
    pub owner: u8,
}
pub struct Journal {
    pub last: u8,
    pub prior: u8,
    pub first: u8,
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn record(log: &mut Journal, code: u8) {
    log.first = log.prior;
    log.prior = log.last;
    log.last = code;
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn take(bank: &mut Pool, id: u8, log: &mut Journal) -> Result<(), u8> {
    if bank.owner != 0 {
        return Err(3);
    }
    if id == 1 {
        record(log, 11);
    } else if id == 2 {
        record(log, 12);
    } else {
        return Err(1);
    }
    bank.owner = id;
    Ok(())
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn release(bank: &mut Pool, id: u8, log: &mut Journal) -> Result<(), u8> {
    if bank.owner != id {
        return Err(1);
    }
    if id == 1 {
        record(log, 21);
    } else if id == 2 {
        record(log, 22);
    } else {
        return Err(1);
    }
    bank.owner = 0;
    Ok(())
}
