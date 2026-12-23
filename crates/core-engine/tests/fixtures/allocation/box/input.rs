#[core_contracts::contract(no_alloc)]
pub fn run(x: u8) {
    let _heap = Box::new(x);
}
