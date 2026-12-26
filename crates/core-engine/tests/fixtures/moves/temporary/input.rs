struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

fn make_guard() -> Fuse {
    Fuse {}
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    let _ = make_guard();
    panic!("too late");
}
