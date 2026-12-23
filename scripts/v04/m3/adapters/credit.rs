#[path = "runtime/adapter.rs"]
mod adapter;
use wallet::{
    __CORE_ENTRY_cancel as VOID, __CORE_ENTRY_commit as PAY, __CORE_ENTRY_post as POST,
    __CORE_ENTRY_reserve as HOLD,
};
fn main() {
    adapter::run(
        "account",
        &[
            (HOLD.1, &[&[0, 1], &[1, 2, 4]]),
            (PAY.1, &[&[1, 2], &[1, 2]]),
            (VOID.1, &[&[0, 1, 2]]),
            (POST.1, &[&[0, 1], &[1, 3]]),
        ],
        || wallet::open(3),
        wallet::snapshot,
        |s, i, a| {
            let rev = a[0] as u32;
            let n = a.get(1).copied().unwrap_or(0) as u32;
            match i {
                0 => (HOLD.2)(s, rev, n),
                1 => (PAY.2)(s, rev, n),
                2 => (VOID.2)(s, rev),
                3 => (POST.2)(s, rev, 2, n),
                _ => unreachable!(),
            }
            .err()
            .unwrap_or(0)
        },
    );
}
