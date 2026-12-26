struct Batch {
    files: Vec<std::fs::File>,
}

#[core_contracts::contract(no_alloc, no_panic)]
fn run(mut batch: Batch) {
    batch.files.clear();
}
