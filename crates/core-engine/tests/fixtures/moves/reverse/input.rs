struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

struct Step {}

impl Drop for Step {
    fn drop(&mut self) {}
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    let first = Fuse {};
    let _ = first;
    let second = Step {};
    let _moved = second;
}
