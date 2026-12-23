#[core_contracts::contract(no_panic)]
pub fn run(x: u8) -> u8 {
    loop {
        break x;
    }
}
