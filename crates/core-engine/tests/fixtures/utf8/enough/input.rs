#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(s: &mut String) {
    if s.capacity() - s.len() >= 2 {
        s.push_str("é");
    }
}
