#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> bool {
    xs.iter()
        .find(|x| {
            let _heap = Box::new(**x);
            true
        })
        .is_some()
}
