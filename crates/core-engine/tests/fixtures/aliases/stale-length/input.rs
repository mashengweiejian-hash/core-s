fn reset(v: &mut Vec<u8>) {
    v.clear();
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &mut Vec<u8>) {
    if !v.is_empty() {
        reset(v);
        let _first = v.get(0).unwrap();
    }
}
