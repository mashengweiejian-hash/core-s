#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) {
    let y = x.reverse_bits();
    if x == 3 { panic!(); }
}
