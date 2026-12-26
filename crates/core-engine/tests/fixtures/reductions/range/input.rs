#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(n: u16) -> Option<u16> {
    (0..n).map(|x| x).max()
}
