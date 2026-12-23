#[core_contracts::contract(no_panic)]
pub fn run(n: u8) -> u8 {
    n << 1
}
