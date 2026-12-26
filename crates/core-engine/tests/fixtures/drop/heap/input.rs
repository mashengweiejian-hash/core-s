pub struct Batch {
    entries: Vec<Box<String>>,
}

impl Drop for Batch {
    fn drop(&mut self) {}
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(_value: Batch) {}
