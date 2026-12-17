use super::*;
use sha2::{Digest, Sha256};
use std::{fs, io::Write};
fn id_of(record: &Value) -> String {
    format!("ce_{:x}", Sha256::digest(record.to_string().as_bytes()))
}
pub fn load(dir: &Path, id: &str) -> Result<Value> {
    if id.len() != 67 || !id.starts_with("ce_") || !id[3..].bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("INVALID_CE_ID");
    }
    let path = dir.join(format!("{id}.json"));
    if path.is_symlink() {
        return Err("INVALID_RECORD");
    }
    let data = fs::read(path).map_err(|_| "COUNTEREXAMPLE_NOT_FOUND")?;
    let value: Value = serde_json::from_slice(&data).map_err(|_| "INVALID_RECORD")?;
    if value["schema"] != "core.ce.v1" || id_of(&value) != id {
        return Err("INVALID_RECORD");
    }
    Ok(value)
}
pub fn save(dir: &Path, record: &Value) -> Result<String> {
    let id = id_of(record);
    fs::create_dir_all(dir).map_err(|_| "EVIDENCE_IO")?;
    let path = dir.join(format!("{id}.json"));
    if path.exists() {
        load(dir, &id)?;
        return Ok(id);
    }
    let tmp = dir.join(format!(".{id}.{}.stage", std::process::id()));
    let mut f = fs::File::create_new(&tmp).map_err(|_| "EVIDENCE_IO")?;
    f.write_all(record.to_string().as_bytes())
        .and_then(|_| f.sync_all())
        .and_then(|_| fs::rename(tmp, path))
        .and_then(|_| fs::File::open(dir)?.sync_all())
        .map_err(|_| "EVIDENCE_IO")?;
    Ok(id)
}
