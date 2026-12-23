#[core_contracts::contract(no_panic)]
pub fn run(d: u8) -> u8 {
    if d == 0 {
        return 0;
    }
    100 / d
}
