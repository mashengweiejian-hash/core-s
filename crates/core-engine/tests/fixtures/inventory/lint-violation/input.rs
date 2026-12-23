#![allow(unused_variables)]

#[core_contracts::contract(no_panic)]
pub fn run(x: u8) {
    if x == 42 {
        panic!();
    }
}
