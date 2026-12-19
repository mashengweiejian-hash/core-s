//! External, replaceable rate provider fixture. No ledger state lives here.
pub fn basis(points: u32) -> u32 {
    points / 100
}

pub fn levy(points: u32) -> u32 {
    points / 200
}
