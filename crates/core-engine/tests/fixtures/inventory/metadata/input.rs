#![doc(html_root_url = "https://example.org/api/")]
#![deny(unused_must_use)]
#![forbid(unsafe_code)]
#![warn(unused_imports)]
#![allow(dead_code)]

struct Printer;
impl Printer {
    fn render(&self) -> String {
        format!("count={}", 7)
    }
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: u8) -> u8 {
    x
}
