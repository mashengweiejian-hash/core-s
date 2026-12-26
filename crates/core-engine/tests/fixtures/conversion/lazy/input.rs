#[derive(Clone, Copy)]
pub enum Fault {
    Missing(u8),
}

fn fail() -> Fault {
    panic!()
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) -> Result<u8, Fault> {
    let y = Some(x).ok_or_else(fail)?;
    Ok(y)
}
