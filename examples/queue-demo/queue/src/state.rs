use permit::pool::Pool;
pub const PENDING: u8 = 0;
pub const HELD: u8 = 1;
pub const DONE: u8 = 2;
pub const RETURNED: u8 = 3;
pub struct Slot {
    pub id: u8,
    pub state: u8,
    pub version: u8,
    pub deadline: u8,
}
pub struct Queue {
    pub first: Slot,
    pub second: Slot,
    pub bank: Pool,
}
fn pending(id: u8) -> Slot {
    Slot {
        id,
        state: PENDING,
        version: 0,
        deadline: 0,
    }
}
pub fn new() -> Queue {
    Queue {
        first: pending(1),
        second: pending(2),
        bank: Pool { owner: 0 },
    }
}
