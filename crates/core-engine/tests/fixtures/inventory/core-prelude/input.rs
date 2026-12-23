#![no_std]

#[core_contracts::contract(no_panic)]
pub fn run(x: u8) -> core::option::Option<u8> {
    if x == 0 {
        return None;
    }
    core::option::Option::Some(x)
}
