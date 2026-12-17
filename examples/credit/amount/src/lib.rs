//! Amounts are measured in indivisible units.
#[core_contracts::contract(no_alloc, no_panic)]
pub fn debit(free: u32, value: u32) -> Result<u32, u8> {
    if value > free {
        return Err(4);
    }
    Ok(free - value)
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn advance(current: u32, expected: u32) -> Result<u32, u8> {
    if current != expected {
        return Err(1);
    }
    if current == u32::MAX {
        return Err(5);
    }
    Ok(current + 1)
}
