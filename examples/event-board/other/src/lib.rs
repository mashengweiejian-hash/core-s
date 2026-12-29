#![no_std]

#[core_contracts::contract(no_alloc, no_panic)]
pub fn idle() -> bool {
    true
}
