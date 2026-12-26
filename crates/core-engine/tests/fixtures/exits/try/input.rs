struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

fn failed() -> Result<(), u8> {
    Err(1u8)
}

#[core_contracts::contract(no_panic)]
pub fn run() -> Result<(), u8> {
    let _guard = Fuse {};
    failed()?;
    Ok(())
}
