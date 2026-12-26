#[core_contracts::contract(no_alloc, no_panic)]
pub const fn run(mut x: u64) -> u64 {
    let mut n = 1;
    while n < 64 {
        x ^= x >> n;
        n <<= 1;
    }
    x
}
