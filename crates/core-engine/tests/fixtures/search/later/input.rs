#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> bool {
    xs.iter().enumerate().any(|(i, _x)| {
        if i != 0 {
            panic!("later");
        }
        false
    })
}
