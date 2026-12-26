#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(s: &String) {
    if !s.is_empty() {
        let _prefix = &s.as_str()[..1];
    }
}
