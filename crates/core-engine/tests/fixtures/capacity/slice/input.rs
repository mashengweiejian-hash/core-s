#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &Vec<u8>) {
    if !v.is_empty() {
        let _first = v.as_slice().get(0).unwrap();
    }
}
