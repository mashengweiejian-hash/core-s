pub struct Batch {
    entries: Vec<std::fs::File>,
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(mut slot: Batch, replacement: Batch) {
    slot = replacement;
}
