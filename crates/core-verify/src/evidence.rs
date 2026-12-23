use super::*;
use sha2::{Digest, Sha256};
use std::fs;
fn id_of(record: &Value) -> String {
    format!("ce_{:x}", Sha256::digest(record.to_string().as_bytes()))
}
pub fn load(dir: &Path, id: &str) -> Result<Value> {
    if id.len() != 67 || !id.starts_with("ce_") || !id[3..].bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("INVALID_CE_ID");
    }
    let path = dir.join(format!("{id}.json"));
    if storage::directory(dir, false).is_err() || storage::regular(&path).is_err() {
        return Err("INVALID_RECORD");
    }
    let data = fs::read(path).map_err(|_| "COUNTEREXAMPLE_NOT_FOUND")?;
    // A duplicate must not disappear before the canonical record ID is checked.
    let value = worker::decode(&data).map_err(|_| "INVALID_RECORD")?;
    if !(value["schema"] == "core.ce.v1"
        || (value["schema"] == "core.ce.v2" && value["mode"] == "invariant"))
        || id_of(&value) != id
    {
        return Err("INVALID_RECORD");
    }
    Ok(value)
}
pub fn save(dir: &Path, record: &Value) -> Result<String> {
    let id = id_of(record);
    storage::directory(dir, true).map_err(|_| "EVIDENCE_IO")?;
    let path = dir.join(format!("{id}.json"));
    if storage::regular(&path).map_err(|_| "INVALID_RECORD")? {
        load(dir, &id)?;
        return Ok(id);
    }
    storage::publish(&path, record.to_string().as_bytes()).map_err(|_| "EVIDENCE_IO")?;
    Ok(id)
}
