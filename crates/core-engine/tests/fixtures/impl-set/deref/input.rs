pub struct Buffer {
    value: u8,
}

impl std::ops::Deref for Buffer {
    type Target = u8;

    fn deref(&self) -> &u8 {
        &self.value
    }
}

#[core_contracts::contract(no_panic)]
pub fn run(dst: &mut Buffer, byte: u8) {
    dst.count_ones();
}
