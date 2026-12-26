pub struct Buffer {
    value: u8,
}

pub trait Sink {
    fn put(&mut self, byte: u8);
}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut dyn Sink, byte: u8) {
    Sink::put(dst, byte);
}
