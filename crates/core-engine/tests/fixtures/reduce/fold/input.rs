#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> u8 {
    xs.iter().fold(0u8, |a, x| a.wrapping_add(*x))
}
