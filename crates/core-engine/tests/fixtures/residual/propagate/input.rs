#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> Option<u8> {
    let n = xs.iter().try_fold(0u8, |a, x| a.checked_add(*x))?;
    Some(n)
}
