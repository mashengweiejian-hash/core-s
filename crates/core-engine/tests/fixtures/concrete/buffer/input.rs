pub struct Buffer {
    value: u8,
}

pub trait Sink {
    fn put(&mut self, byte: u8);
}

pub struct Fuse {
    value: u8,
}

impl Sink for Buffer {
    fn put(&mut self, byte: u8) {
        self.value = byte;
    }
}

impl Sink for Fuse {
    fn put(&mut self, byte: u8) {
        panic!();
    }
}

// Concrete receivers have inherent methods with the opposite behavior.
// Resolution inside emit must use the trait bound on T instead.
impl Buffer {
    fn put(&mut self, byte: u8) {
        panic!();
    }
}

impl Fuse {
    fn put(&mut self, byte: u8) {
        self.value = byte;
    }
}

fn emit<T: Sink>(dst: &mut T, byte: u8) {
    dst.put(byte);
}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut Buffer, byte: u8) {
    emit(dst, byte);
}
