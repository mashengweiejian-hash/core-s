#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &mut [u8]) -> Option<u8> {
    xs.iter().map(|&x| x).max()
}
