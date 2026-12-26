trait Sink {
    fn put(&mut self, byte: u8) -> bool;
}

struct Buffer {
    bytes: Vec<u8>,
}

impl Sink for Buffer {
    fn put(&mut self, byte: u8) -> bool {
        if self.bytes.len() == self.bytes.capacity() {
            return false;
        }
        self.bytes.push(byte);
        true
    }
}

fn emit<T: Sink>(dst: &mut T, byte: u8) -> bool {
    dst.put(byte)
}

#[core_contracts::contract(no_alloc, no_panic)]
fn enqueue(dst: &mut Buffer, byte: u8) -> bool {
    emit(dst, byte)
}
