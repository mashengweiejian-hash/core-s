// Synthetic blockers only. Each function's name selects its expected first reason.

#[core_contracts::contract(no_panic)]
pub fn unsupported_signature(value: String) -> usize {
    value.len()
}

#[core_contracts::contract(no_panic)]
pub fn text_iterator(value: &str) -> usize {
    value.chars().count()
}

#[core_contracts::contract(no_panic)]
pub fn unmodeled_operator(scale: f32) -> f32 {
    scale * scale
}

#[core_contracts::contract(no_panic)]
pub fn block_item(value: u8) -> bool {
    const LIMIT: u8 = 45;
    value > LIMIT
}

#[core_contracts::contract(no_panic)]
pub fn signed_literal() -> f64 {
    -0.125
}

#[core_contracts::contract(no_panic)]
pub fn unresolved_value() -> f64 {
    std::f64::consts::TAU
}

pub struct Packet {
    pub payload: Vec<u8>,
}

#[core_contracts::contract(no_panic)]
pub fn unproven_heap_drop(item: Packet) -> usize {
    item.payload.len()
}

mod dimensions {
    pub type Width = u8;
}
pub use dimensions::Width;

#[core_contracts::contract(no_panic)]
pub fn unmodeled_reexport(value: Width) -> bool {
    value > 0
}

#[core_contracts::contract(no_panic)]
pub fn unsupported_expression(value: u8) -> (u8, bool) {
    (value, value > 0)
}

#[core_contracts::contract(no_panic)]
pub fn record_type(buf: &mut [u8]) -> usize {
    buf.len()
}

pub type Grid = Vec<Vec<u8>>;

#[core_contracts::contract(no_panic)]
pub fn unmodeled_type_alias(grid: Grid) -> usize {
    grid.len()
}

#[core_contracts::contract(no_panic)]
pub fn iterator(data: &[u8]) -> bool {
    for value in data.iter().rev() {
        if *value == 9 {
            return true;
        }
    }
    false
}

pub struct Flag {
    pub enabled: bool,
}
impl Default for Flag {
    fn default() -> Self {
        Self { enabled: true }
    }
}

#[core_contracts::contract(no_panic)]
pub fn unmodeled_trait_impl(flag: Flag) -> bool {
    flag.enabled
}

#[core_contracts::contract(no_panic)]
pub fn unresolved_call() -> String {
    String::new()
}
