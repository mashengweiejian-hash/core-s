#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) {
    if x == 3 { panic!(); } else { let y = x.reverse_bits(); }
}
