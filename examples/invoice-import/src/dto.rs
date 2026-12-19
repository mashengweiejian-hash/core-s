#[derive(serde::Deserialize, serde::Serialize)]
pub struct Invoice {
    pub number: String,
    pub cents: u32,
}
