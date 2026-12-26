#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: f32) {
    if x != x {
        panic!()
    }
}
