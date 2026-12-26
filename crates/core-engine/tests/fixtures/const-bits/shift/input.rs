#[core_contracts::contract(no_alloc, no_panic)]
pub const fn run(x: u8, n: u8) -> u8 {
    x << n
}
