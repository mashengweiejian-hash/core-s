struct Reserve {}

impl Drop for Reserve {
    fn drop(&mut self) {
        let _one = Box::new(1u8);
    }
}

#[core_contracts::contract(no_alloc)]
pub fn run() {
    let _guard = Reserve {};
    panic!("unwind");
}
