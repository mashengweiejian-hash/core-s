pub enum Message {
    Text(&'static str),
    Foreign(std::fs::File),
}

#[core_contracts::contract(no_panic)]
pub fn run(_value: Message) {}
