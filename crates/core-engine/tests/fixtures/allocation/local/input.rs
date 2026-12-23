#[core_contracts::contract(no_alloc)]
pub fn run(x: u8) -> u8 {
    let local = x;
    local
}
