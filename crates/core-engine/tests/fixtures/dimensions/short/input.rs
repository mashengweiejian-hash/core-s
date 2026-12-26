const BASE: usize = 1;
const N: usize = BASE + 1;
type Row = [u8; N];
type Table = Row;

fn slot() -> usize {
    2
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(data: &Table) -> u8 {
    data[slot()]
}
