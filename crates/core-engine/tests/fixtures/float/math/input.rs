use std::f64::consts::PI as ANGLE;

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(x: f64) -> f64 {
    const D: f64 = -3.0 / 2.0;
    ((x * ANGLE).sin() % 0.0).cos().abs().sqrt().powf(D).powi(-2)
}
