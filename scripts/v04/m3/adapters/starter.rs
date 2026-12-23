#[path = "runtime/adapter.rs"]
mod adapter;
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
fn main() {
    adapter::run(
        "meter",
        &[(SPEND.1, &[&[0, 1, 2, 4]])],
        || Meter { remaining: 3 },
        |x| x.remaining,
        |s, _, a| (SPEND.2)(s, a[0] as u8).err().unwrap_or(0),
    );
}
