macro_rules! vec { ($e:expr) => { () } }
#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) {
    let _ = vec![x];
}
