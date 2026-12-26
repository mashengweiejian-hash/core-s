pub struct Buffer {
    value: u8,
}

pub trait Sink {
    fn put(&mut self, byte: u8);
}

impl Sink for Buffer {
    fn put(&mut self, byte: u8) {
        self.value = byte;
    }
}

trait Audit {
    fn inspect(&self);
}

impl Audit for Buffer {
    fn inspect(&self) {
        panic!();
    }
}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut Buffer, byte: u8) {
    dst.put(byte);
}
