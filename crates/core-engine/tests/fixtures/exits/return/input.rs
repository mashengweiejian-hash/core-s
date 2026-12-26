struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

#[core_contracts::contract(no_panic)]
pub fn run(flag: bool) {
    let slot: Fuse;
    if flag {
        slot = Fuse {};
        return;
    }
}
