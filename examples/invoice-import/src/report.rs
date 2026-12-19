use crate::dto::Invoice;

pub fn encode(invoice: &Invoice) -> Result<String, serde_json::Error> {
    serde_json::to_string(invoice)
}

pub fn receipt(invoice: &Invoice) -> String {
    let fee = crate::pricing::quote(invoice.cents);
    format!("{} fee={fee}", invoice.number)
}

pub fn summarize(invoices: &[Invoice]) -> Vec<String> {
    invoices.iter().map(receipt).collect()
}
