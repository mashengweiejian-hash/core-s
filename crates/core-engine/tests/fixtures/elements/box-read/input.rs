#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(item: Box<u8>) -> u8 {
    *item
}
