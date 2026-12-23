use crate::dto::Invoice;
use crate::ledger::Balance;

pub fn parse(line: &str) -> Result<Invoice, serde_json::Error> {
    serde_json::from_str(line)
}

pub fn post(balance: &mut Balance, line: &str) -> Result<Invoice, String> {
    let invoice = parse(line).map_err(|err| err.to_string())?;
    crate::ledger::debit(balance, invoice.cents).map_err(|_| String::from("insufficient funds"))?;
    Ok(invoice)
}

pub fn read_batch(text: &str) -> Result<Vec<Invoice>, serde_json::Error> {
    text.lines().map(parse).collect()
}
