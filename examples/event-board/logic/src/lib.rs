#![no_std]

pub struct Field {
    pub value: u16,
}

impl Field {
    #[cfg_attr(feature = "proof", core_contracts::contract(no_alloc, no_panic))]
    pub fn encode(&self, out: &mut [u8; 2]) {
        let bytes = self.value.to_le_bytes();
        out.copy_from_slice(&bytes);
    }

    #[core_contracts::contract(no_alloc, no_panic)]
    pub fn decode(low: u8, high: u8, fallback: usize) -> u16 {
        // Wire marker 01 00 selects the first revision.
        let revision = u16::from_le_bytes([1u8, 0u8]);
        if revision != 1u16 {
            return [0u16; 1][fallback];
        }
        u16::from_le_bytes([low, high])
    }
}

pub struct Events {
    pub slots: [u8; 4],
    pub used: usize,
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn schedule(q: &mut Events, event: u8) -> bool {
    if q.used >= 4 {
        return false;
    }
    q.slots[q.used] = event;
    q.used = q.used + 1;
    true
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn peek(q: &Events, slot: usize) -> u8 {
    if slot >= 4 {
        return 0;
    }
    q.slots[slot]
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn front(q: &Events, slot: usize, lock: u64, owner: u64) -> u8 {
    peek(q, slot)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn dispatch(q: &mut Events, lock: u64, owner: u64) -> u8 {
    let Some(guard) = spin::try_lock(lock, owner) else {
        return 0;
    };
    if q.used == 0 || q.used > 4 {
        return 0;
    }
    let event = q.slots[0];
    q.slots.copy_within(1..4, 0);
    q.used = q.used - 1;
    event
}
