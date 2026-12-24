//! An opt-in L2 binding is an exact selector, never a protocol fallback.
//! The pinned test tree is relative to its Cargo package, including helper modules.
use crate::{project::Project, snapshot::Snapshot, Error::Blocked, Result};
use core_engine::digest;
use serde_json::Value;
use std::{collections::BTreeMap, path::Path};

pub type Bindings = BTreeMap<String, Value>;

pub fn parse(raw: &Value) -> Result<Bindings> {
    let mut index = Bindings::new();
    if raw.is_null() {
        return Ok(index);
    }
    for row in raw.as_array().ok_or(Blocked("L2_BINDING"))? {
        let id = row["symbol"].as_str().ok_or(Blocked("L2_BINDING"))?;
        if !matches!(
            (row["mode"].as_str(), row["protocol"].as_u64()),
            (Some("reference"), Some(1)) | (Some("invariant"), Some(2))
        ) {
            return Err(Blocked("L2_BINDING_PROTOCOL"));
        }
        if row.as_object().is_none_or(|r| r.len() != 8)
            || row["target"] != "core_verify"
            || row["package"].as_str().is_none_or(str::is_empty)
            || row["entry"].as_str().is_none_or(str::is_empty)
            || row["clauses"]
                .as_array()
                .is_none_or(|a| a.is_empty() || !a.iter().all(Value::is_string))
            || row["tests_sha256"].as_str().is_none_or(|s| {
                s.len() != 64
                    || !s
                        .bytes()
                        .all(|x| x.is_ascii_hexdigit() && !x.is_ascii_uppercase())
            })
            || index.insert(id.to_owned(), row.clone()).is_some()
        {
            return Err(Blocked("L2_BINDING"));
        }
    }
    Ok(index)
}

// A diff can still report a lost binding when its declaration becomes
// malformed. Null is an invalid sentinel, never an executable selection.
pub(crate) fn inventory(raw: &Value) -> Result<Bindings> {
    if raw.is_null() {
        return Ok(Bindings::new());
    }
    let mut out = Bindings::new();
    for row in raw.as_array().ok_or(Blocked("L2_BINDING"))? {
        let id = row["symbol"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(Blocked("L2_BINDING"))?;
        let valid = parse(&Value::Array(vec![row.clone()])).is_ok();
        out.entry(id.to_owned())
            .and_modify(|v| *v = Value::Null)
            .or_insert_with(|| if valid { row.clone() } else { Value::Null });
    }
    Ok(out)
}

pub(crate) fn tree(s: &Snapshot, dir: &Path) -> Result<String> {
    let base = dir.join("tests");
    let mut hashes = BTreeMap::new();
    for (path, hash) in &s.sources {
        if let Ok(rel) = path.strip_prefix(&base) {
            let name = rel.to_str().ok_or(Blocked("L2_BINDING_PATH"))?;
            if name.contains(['\r', '\n']) || (cfg!(unix) && name.contains('\\')) {
                return Err(Blocked("L2_BINDING_PATH"));
            }
            hashes.insert(name.replace('\\', "/"), hash);
        }
    }
    if !hashes.contains_key("core_verify.rs") {
        return Err(Blocked("L2_BINDING_TARGET"));
    }
    let mut text = String::new();
    for (path, hash) in hashes {
        text.push_str(&format!("{hash}  {path}\n"));
    }
    Ok(digest(text))
}

pub fn validate(p: &Project, s: &Snapshot, db: &Value) -> Result<()> {
    for (id, row) in &p.bindings {
        validate_one(p, s, db, id, row)?;
    }
    Ok(())
}
pub(crate) fn validate_one(
    p: &Project,
    s: &Snapshot,
    db: &Value,
    id: &str,
    row: &Value,
) -> Result<()> {
    let lib = id.split("::").next().ok_or(Blocked("L2_BINDING_TARGET"))?;
    let (pkg, package, dir) = p.adapters.get(lib).ok_or(Blocked("L2_BINDING_TARGET"))?;
    if !p.units.contains_key(pkg) || row["package"] != package.as_str() {
        return Err(Blocked("L2_BINDING_TARGET"));
    }
    if row["tests_sha256"] != tree(s, dir)? {
        return Err(Blocked("L2_BINDING_IDENTITY"));
    }
    let sym = &db["symbols"][id];
    if sym["id"] != id
        || sym["entry"]["version"] != 1
        || row["entry"] != sym["entry"]["action"]
        || row["clauses"] != sym["declared"]["pending_l2"]
    {
        return Err(Blocked("L2_BINDING_DECLARATION"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn explicit_unique_mode_and_target() {
        let mut row = json!({"symbol":"a::f","entry":"spend","package":"p","target":"core_verify",
            "tests_sha256":"b".repeat(64),"clauses":["c"],"mode":"invariant","protocol":2});
        assert!(parse(&Value::Null).unwrap_or_default().is_empty());
        assert!(parse(&json!([row])).is_ok());
        assert!(parse(&json!([row, row])).is_err());
        row["protocol"] = json!(1);
        assert!(parse(&json!([row])).is_err());
        row["mode"] = json!("reference");
        assert!(parse(&json!([row])).is_ok());
        row["fallback"] = json!(true);
        assert!(parse(&json!([row])).is_err());
    }
}
