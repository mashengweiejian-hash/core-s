struct Vec;

impl Vec {
    fn push(&mut self, _byte: u8) {
        panic!("namesake");
    }
}

#[core_contracts::contract(no_alloc, no_panic)]
fn run(v: &mut Vec) {
    v.push(7);
}
