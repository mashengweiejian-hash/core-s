fn explode(_x: u8) -> bool {
    panic!("mapped")
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) {
    let _ = xs.iter().map(|x| explode(*x)).any(|b| b);
}
