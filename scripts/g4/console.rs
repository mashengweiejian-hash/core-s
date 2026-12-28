// SPDX-License-Identifier: MIT
// Fixed-size console specialization of Tock kernel RingBuffer, release-2.2.
// Copyright Tock Contributors 2022. See tock/LICENSE-MIT.
#![no_std]

extern crate alloc;

pub struct RingBuffer {
    pub ring: [u8; 8],
    pub head: usize,
    pub tail: usize,
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn has_elements(head: usize, tail: usize) -> bool {
    head != tail
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn enqueue(q: &mut RingBuffer, val: u8) -> bool {
    if q.tail >= 8 {
        return false;
    }
    let next = (q.tail + 1) & 7;
    if q.head == next {
        return false;
    }
    q.ring[q.tail] = val;
    q.tail = next;
    true
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn peek(q: &RingBuffer) -> u8 {
    if q.head >= 8 {
        return 0;
    }
    q.ring[q.head]
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn front(q: &RingBuffer, lock: u64, owner: u64) -> u8 {
    if !has_elements(q.head, q.tail) {
        return 0;
    }
    peek(q)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn has_newline(chunk: &[u8]) -> bool {
    chunk.iter().rev().any(|byte| *byte == 10)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn read_budget(chunk: &alloc::vec::Vec<u8>) -> usize {
    core::cmp::min(chunk.len(), 7)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn irq_enqueue(q: &mut RingBuffer, val: u8, cpu: u64, context: u64, level: u64, saved: u64) -> bool {
    let Some(guard) = irq::disable(cpu, context, level, saved) else {
        return false;
    };
    enqueue(q, val)
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn dequeue(q: &mut RingBuffer, lock: u64, owner: u64) -> u8 {
    let Some(mut guard) = spin::try_lock(lock, owner) else {
        return 0;
    };
    if q.head >= 8 || q.head == q.tail {
        return 0;
    }
    let byte = q.ring[q.head];
    q.head = (q.head + 1) & 7;
    spin::unlock(&mut guard, lock, owner);
    byte
}
