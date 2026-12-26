struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

enum Message {
    Text(&'static str),
    Count { number: u8 },
    Broken(Fuse),
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run() {
    let _message = Message::Broken(Fuse {});
}
