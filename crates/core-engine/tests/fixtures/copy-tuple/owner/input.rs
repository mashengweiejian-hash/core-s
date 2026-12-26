pub struct Pair(String, u8);

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(p: Pair) -> u8 {
    let Pair(_, hi) = p;
    hi
}
