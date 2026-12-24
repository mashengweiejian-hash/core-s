//! A proposal never grants authority. Hash the canonical proposal with the
//! actual Cargo node, including its absolute package identity and configuration.
use super::*;

/// A redirected library can already fail the package walk. Specialize only
/// that rejection, without opening a library or following a proposed path.
pub(super) fn redirected_library(m: &Value, package: &Value, dir: &Path) -> bool {
    let Some(rows) = m["metadata"]["core"]["trusted_boundary"].as_array() else {
        return false;
    };
    rows.iter().any(|row| {
        let Some(path) = row["library"].as_str().map(Path::new) else {
            return false;
        };
        row["kind"] == "ffi"
            && row["package"] == package["name"]
            && row["package_version"] == package["version"]
            && path.is_absolute()
            && path
                .parent()
                .is_some_and(|parent| crate::paths::same_dir(parent, dir))
            && path.file_name().is_some_and(|leaf| {
                dir.join(leaf)
                    .symlink_metadata()
                    .is_ok_and(|m| core_verify::storage::redirected(&m))
            })
    })
}

pub(super) fn bind(
    row: &Value,
    dep: Option<(&str, &External<'_>)>,
    permit: &Value,
    now: u64,
    end: &mut u64,
    o: &Options,
) -> Result<(String, Value)> {
    let binding = text(row, "binding")?;
    let (unit, alias) = binding.split_once("::").ok_or(Blocked("BAD_BINDING"))?;
    let path = text(row, "path")?;
    let mut info = row.clone();
    let call = format!("{unit}::@{alias}::{path}");
    let raw = dep.map(|(owner, d)| {
        json!([
            o.diff_ids.get(owner).map_or(owner, String::as_str),
            d.package["id"]
                .as_str()
                .and_then(|id| o.diff_ids.get(id))
                .map_or_else(|| d.package["id"].clone(), |id| json!(id)),
            d.package["version"],
            d.hash,
            d.features
        ])
    });
    let token = digest(json!([row, raw, o.selection()]).to_string());
    let err = validate(row, dep.map(|v| v.1), permit, now, end, &token).err();
    info["digest"] = json!(token);
    info["reason"] = json!(err);
    Ok((call, info))
}
fn validate(
    r: &Value,
    d: Option<&External<'_>>,
    permit: &Value,
    now: u64,
    end: &mut u64,
    token: &str,
) -> std::result::Result<(), &'static str> {
    let d = d.ok_or("BOUNDARY_PACKAGE")?;
    for k in [
        "id",
        "owner",
        "review",
        "reason",
        "target",
        "signature",
        "version",
        "source",
        "path",
        "kind",
    ] {
        if text(r, k).is_err() {
            return Err("BOUNDARY_DECLARATION");
        }
    }
    let expires = r["expires"].as_u64().ok_or("BOUNDARY_EXPIRY")?;
    if expires <= now {
        return Err("BOUNDARY_EXPIRED");
    }
    if permit["digest"] != token
        || permit["expires"] != expires
        || permit["roots"] != r["roots"]
        || !r["roots"]
            .as_array()
            .is_some_and(|v| !v.is_empty() && v.iter().all(Value::is_string))
    {
        return Err("BOUNDARY_UNAPPROVED");
    }
    *end = (*end).min(expires);
    if r["writes"] != json!([])
        || r.get("must_consume").is_some()
        || r["no_alloc"] != true
        || r["no_panic"] != true
    {
        return Err("BOUNDARY_EFFECTS");
    }
    let [lo, hi, min_ret, max_ret] = ["min", "max", "result_min", "result_max"]
        .map(|k| r[k].as_u64().and_then(|n| u32::try_from(n).ok()));
    if lo.is_none() || min_ret.is_none() || lo > hi || min_ret > max_ret {
        return Err("BOUNDARY_INTERVAL");
    }
    let p = d.package;
    if !p["dependencies"].as_array().is_some_and(Vec::is_empty)
        || p["name"] != r["package"]
        || p["version"] != r["package_version"]
        || r["source"] != "path"
        || !p["source"].is_null()
        || !list(p, "targets").is_ok_and(|t| {
            t.iter().any(|v| {
                v["kind"][0] == "lib" && crate::paths::source(v["src_path"].as_str(), &d.src)
            })
        })
    {
        return Err("BOUNDARY_IDENTITY");
    }
    let src = fs::read_to_string(&d.src).map_err(|_| "BOUNDARY_SOURCE")?;
    if r["kind"] == "ffi" {
        let file = r["library"].as_str().map(Path::new).ok_or("FFI_LIBRARY")?;
        if !file.is_absolute()
            || !crate::paths::direct(file)
            || !file
                .parent()
                .zip(d.src.parent().and_then(Path::parent))
                .is_some_and(|(parent, root)| crate::paths::same_dir(parent, root))
            || !matches!(file.extension().and_then(|v| v.to_str()), Some("a" | "lib"))
            || r["library_sha256"] != digest(fs::read(file).map_err(|_| "FFI_LIBRARY")?)
            || r["abi"] != "C"
            || r["no_callback"] != true
            || r["no_unwind"] != true
            || r["memory"] != "scalar-only"
            || r["resolution"] != "static-verbatim"
        {
            return Err("FFI_LIBRARY");
        }
    } else if r["kind"] != "rust" {
        return Err("BOUNDARY_KIND");
    }
    if !core_engine::boundary_signature(&src, r) {
        return Err("BOUNDARY_SIGNATURE");
    }
    Ok(())
}

#[cfg(all(test, target_os = "macos"))]
mod tests;
