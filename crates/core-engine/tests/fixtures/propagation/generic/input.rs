fn leaf<T>(x: T) -> T {
    x
}

fn relay(x: u8) -> u8 {
    leaf(x)
}

#[core_contracts::contract(no_alloc)]
pub fn run(x: u8) -> u8 {
    relay(x)
}
