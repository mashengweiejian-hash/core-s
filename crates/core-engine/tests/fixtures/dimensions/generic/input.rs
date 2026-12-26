type Table<T> = [T; 4];

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(data: &Table<u8>) -> u8 {
    data[0]
}
