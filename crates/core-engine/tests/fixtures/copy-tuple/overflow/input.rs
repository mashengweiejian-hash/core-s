#[derive(Clone, Copy)]
pub struct Pair(u8, u8);

fn low(Pair(a, _): Pair) -> u8 {
    a
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(p: Pair) -> u8 {
    let Pair(lo, _) = p;
    let _also = low(p);
    lo + 1
}
