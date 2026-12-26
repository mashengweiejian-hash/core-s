pub struct Buffer {
    value: u8,
}

pub trait Sink {
    fn put(&mut self, byte: u8) {
        panic!();
    }
}

impl Sink for Buffer {}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut Buffer, byte: u8) {
    dst.put(byte);
}
