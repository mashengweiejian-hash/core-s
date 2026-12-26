fn advance(value: u8) -> Option<u8> {
    value.checked_add(1)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn next_slot(previous: Option<u8>) -> Option<u8> {
    advance(previous.unwrap_or(0))
}
