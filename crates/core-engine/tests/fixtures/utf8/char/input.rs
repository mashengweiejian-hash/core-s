#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(s: &mut String, ch: char) {
    if s.capacity() - s.len() >= 4 {
        s.push(ch);
    }
}
