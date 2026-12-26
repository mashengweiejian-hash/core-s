#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> u8 {
    let mut count = 0u8;
    let _ = xs
        .iter()
        .map(|x| {
            count = *x;
            *x
        })
        .any(|n| n == 0);
    count
}
