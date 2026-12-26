#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8], key: u8) -> bool {
    xs.iter()
        .filter(|x| **x != 0)
        .find(|x| **x == key)
        .is_some()
}
