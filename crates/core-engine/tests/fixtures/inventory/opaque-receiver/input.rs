#![forbid(unsafe_code)]

pub struct Token;
impl Token {
    fn issue() -> u8 {
        7
    }
}

#[core_contracts::contract(no_alloc)]
pub fn run() -> u8 {
    Token::issue()
}
