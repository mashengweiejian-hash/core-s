fn append(v: &mut Vec<u8>) {
    v.push(7);
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &mut Vec<u8>) {
    if v.len() < v.capacity() {
        append(v);
        if v.len() < v.capacity() {
            v.push(9);
        }
    }
}
