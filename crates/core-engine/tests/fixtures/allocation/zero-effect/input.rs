#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) {
    let _empty = vec![Box::new(x); 0];
}
