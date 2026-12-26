#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: f64) -> f64 {
    x.clamp(0.0, 1.0)
}
