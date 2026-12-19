#[path = "runtime/adapter.rs"]
mod adapter;
use invoice_import::ledger::{__CORE_ENTRY_debit_invoice as DEBIT, Balance};
fn main() {
    adapter::run(
        "balance",
        &[(DEBIT.1, &[&[0, 1, 2, 4, 4294967295]])],
        || Balance { cents: 3 },
        |x| x.cents,
        |s, _, a| (DEBIT.2)(s, a[0] as u32).err().unwrap_or(0),
    );
}
