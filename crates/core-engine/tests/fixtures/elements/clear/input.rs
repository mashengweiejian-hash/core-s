#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(v: &mut Vec<Box<String>>) {
    v.clear();
}
