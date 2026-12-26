fn explode(_x: u8) -> u8 {
    panic!()
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> Option<u8> {
    xs.iter().map(|&x| explode(x)).max()
}
