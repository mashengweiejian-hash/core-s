#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &mut Vec<u8>, byte: u8) {
    if v.pop().is_some() {
        v.push(byte);
    }
}
