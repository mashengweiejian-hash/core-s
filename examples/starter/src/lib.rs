//! Replace the example domain and independent test oracle together when starting a project.
pub struct Meter {
    pub remaining: u8,
}

#[core_contracts::entry(use_units)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(meter)))]
pub fn spend(meter: &mut Meter, amount: u8) -> Result<(), u8> {
    if amount > meter.remaining {
        return Err(1);
    }
    let next = meter.remaining - amount;
    meter.remaining = next;
    Ok(())
}
