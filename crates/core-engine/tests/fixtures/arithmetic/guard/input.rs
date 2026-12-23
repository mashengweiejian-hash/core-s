#[core_contracts::contract(no_panic)]
pub fn run(n: u8) -> u8 {
    if n == 255 {
        return n;
    }
    n + 1
}
