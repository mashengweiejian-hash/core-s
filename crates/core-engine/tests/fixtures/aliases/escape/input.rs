fn expose(v: &mut Vec<u8>) -> &mut Vec<u8> {
    v
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &mut Vec<u8>) {
    let _alias = expose(v);
}
