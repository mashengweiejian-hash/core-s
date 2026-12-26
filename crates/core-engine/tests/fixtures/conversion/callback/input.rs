pub struct Other(u8);

impl From<u8> for Other {
    fn from(x: u8) -> Self {
        Other(x)
    }
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: Result<u8, u8>) -> Result<u8, Other> {
    Ok(x?)
}
