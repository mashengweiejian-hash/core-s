#[core_contracts::contract(no_alloc, no_panic)]
pub fn quote(amount: u32) -> u32 {
    rates::basis(amount)
}
