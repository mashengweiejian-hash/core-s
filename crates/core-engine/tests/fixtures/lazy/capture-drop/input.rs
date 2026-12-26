struct Guard {}

impl Drop for Guard {
    fn drop(&mut self) {
        panic!("guard");
    }
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) {
    let guard = Guard {};
    let _ = xs.iter().map(move |x| {
        let _ = &guard;
        *x
    });
}
