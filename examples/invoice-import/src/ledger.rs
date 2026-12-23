pub struct Balance {
    pub cents: u32,
}

#[cfg(not(feature = "external-hot"))]
fn due(amount: u32) -> u32 {
    amount
}

#[cfg(feature = "external-hot")]
fn due(amount: u32) -> u32 {
    rates::levy(amount)
}

#[core_contracts::entry(debit_invoice)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(balance)))]
pub fn debit(balance: &mut Balance, amount: u32) -> Result<(), u8> {
    let charge = due(amount);
    if charge > balance.cents {
        return Err(1);
    }
    balance.cents -= charge;
    Ok(())
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn reverse(balance: &mut Balance, amount: u32) -> Result<(), u8> {
    balance.cents = balance.cents.checked_add(amount).ok_or(2u8)?;
    Ok(())
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn covers(cents: u32, amount: u32) -> bool {
    cents >= amount
}
