type Small = u8;

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: Result<u8, Small>) -> Result<u8, u16> {
    Ok(x?)
}
