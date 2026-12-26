struct Unmodeled {}

impl Drop for Unmodeled {
    fn drop(&mut self) {
        assert!(true);
    }
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    let _guard = Unmodeled {};
}
