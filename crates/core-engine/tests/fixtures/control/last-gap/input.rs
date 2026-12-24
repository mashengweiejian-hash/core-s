#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) {
    let _heap = vec![x];
    let y = x.reverse_bits();
}
