pub struct Buffer {
    value: u8,
}

pub trait Sink {
    fn put(&mut self, byte: u8);
}

impl Sink for Buffer {
    fn put(&mut self, byte: u8) {
        panic!();
    }
}

impl Buffer {
    fn put(&mut self, byte: u8) {
        self.value = byte;
    }
}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut Buffer, byte: u8) {
    <Buffer as Sink>::put(dst, byte);
}
