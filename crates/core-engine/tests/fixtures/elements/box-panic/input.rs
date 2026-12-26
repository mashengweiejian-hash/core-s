struct Fuse {
    byte: u8,
}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

#[core_contracts::contract(no_panic)]
fn run(_item: Box<Fuse>) {}
