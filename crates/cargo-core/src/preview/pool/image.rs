//! Store complete reviewed dependency units. Cargo's own fingerprints are
//! opaque bytes, never a public cache API. A layout change means a cold build.
use super::*;
use std::{collections::BTreeMap, io::Write, time::SystemTime};

const NAMES: [&str; 6] = [
    "core-contracts",
    "core-spec",
    "syn",
    "quote",
    "unicode-ident",
    "proc-macro2",
];

const EXTRA: [&str; 6] = [
    "serde",
    "serde-core",
    "serde-json",
    "itoa",
    "memchr",
    "zmij",
];
fn script_package(name: &str) -> bool {
    matches!(
        name,
        "proc-macro2" | "quote" | "serde" | "serde_core" | "serde_json" | "zmij"
    )
}

fn member(path: &str) -> bool {
    if path.len() > 240
        || path.contains("..")
        || !path.split('/').all(|s| {
            !s.is_empty()
                && !s.ends_with('.')
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
        })
    {
        return false;
    }
    let parts: Vec<_> = path.split('/').collect();
    let (name, hash) = match parts.as_slice() {
        ["debug", "deps", file] => {
            let Some((name, rest)) = file.split_once('-') else {
                return false;
            };
            (
                name.strip_prefix("lib").unwrap_or(name).replace('_', "-"),
                rest.split('.').next().unwrap_or(""),
            )
        }
        ["debug", dir, unit, file] if matches!(*dir, "build" | ".fingerprint") => {
            if *file == "stderr" || file.starts_with("output-") {
                return false;
            }
            let Some((name, hash)) = unit.rsplit_once('-') else {
                return false;
            };
            if *dir == "build" && !script_package(name) {
                return false;
            }
            (name.to_owned(), hash)
        }
        ["debug", "build", unit, "out", "private.rs"] => {
            let Some((name, hash)) = unit.rsplit_once('-') else {
                return false;
            };
            if !matches!(name, "serde" | "serde_core") {
                return false;
            }
            (name.to_string(), hash)
        }
        // Cargo 1.100 groups each unit by package and hash instead of
        // spreading it over deps, .fingerprint and build.
        ["debug", "build", name @ ("serde" | "serde_core"), hash, "run", "out", "private.rs"] => {
            (name.to_string(), *hash)
        }
        ["debug", "build", name, hash, dir, file] => {
            let script = script_package(name);
            let lib = name.replace('-', "_");
            let allowed = match *dir {
                "run" | "out" if *file == "private.rs" => matches!(*name, "serde" | "serde_core"),
                "run" => script && matches!(*file, "stdout" | "root-output" | "invoked.timestamp"),
                "out" => {
                    let stem = file.split('.').next().unwrap_or("");
                    (script && stem == "build_script_build")
                        || stem == format!("{lib}-{hash}")
                        || stem == format!("lib{lib}-{hash}")
                }
                "fingerprint" => {
                    let stem = file.strip_suffix(".json").unwrap_or(file);
                    let unit = ["dep-", "output-"]
                        .iter()
                        .find_map(|p| stem.strip_prefix(p))
                        .unwrap_or(stem);
                    *file == "invoked.timestamp"
                        || unit == format!("lib-{lib}")
                        || script
                            && matches!(
                                unit,
                                "build-script-build-script-build"
                                    | "run-build-script-build-script-build"
                            )
                }
                _ => false,
            };
            if !allowed {
                return false;
            }
            (name.to_string(), *hash)
        }
        _ => return false,
    };
    let normalized = name.replace('_', "-");
    (NAMES.contains(&name.as_str())
        || normalized == "serde-derive"
        || EXTRA.contains(&normalized.as_str()))
        && hash.len() == 16
        && hash.bytes().all(|b| b.is_ascii_hexdigit())
}

fn walk(
    base: &Path,
    dir: &Path,
    found: &mut Vec<(SystemTime, String, PathBuf)>,
    stage: &mut &'static str,
) -> Option<()> {
    *stage = "walk";
    for entry in fs::read_dir(dir).ok()? {
        let p = entry.ok()?.path();
        let m = fs::symlink_metadata(&p).ok()?;
        require(!storage::redirected(&m))?;
        let sub = p.strip_prefix(base).ok()?.to_str()?.replace('\\', "/");
        if sub.contains("core_pool_probe") {
            continue;
        }
        if m.is_dir() {
            *stage = "depth";
            let depth = sub.split('/').count();
            require(depth <= 5 || depth == 6 && sub.ends_with("/run/out"))?;
            walk(base, &p, found, stage)?;
        } else {
            require(m.is_file())?;
            if sub.ends_with("/stderr") && m.len() == 0 {
                continue;
            }
            *stage = "member";
            require(member(&sub))?;
            *stage = "count";
            require(found.len() < 256)?;
            found.push((m.modified().ok()?, sub, p));
        }
        *stage = "walk";
    }
    Some(())
}

pub(super) fn pack(
    target: &Path,
    stdout: &[u8],
    packages: &BTreeSet<String>,
    stage: &mut &'static str,
) -> Option<Vec<u8>> {
    let mut recorded = BTreeSet::new();
    let mut required = BTreeSet::new();
    let mut scripts = 0;
    let mut finished = 0;
    let full = packages.len() == FULL;
    for line in stdout.split(|b| *b == b'\n').filter(|l| !l.is_empty()) {
        let e: Value = serde_json::from_slice(line).ok()?;
        match e["reason"].as_str()? {
            "build-finished" => {
                *stage = "finish";
                require(e["success"] == true)?;
                let mut names = NAMES.to_vec();
                if packages.len() >= 8 {
                    names.extend(["syn", "serde-derive"]);
                }
                if full {
                    names.extend(EXTRA);
                }
                names.sort();
                require(
                    recorded
                        .iter()
                        .map(|(n, _): &(String, String)| n.as_str())
                        .eq(names)
                        && scripts == if full { 6 } else { 2 },
                )?;
                scripts = 0;
                recorded.clear();
                finished += 1;
            }
            "build-script-executed" => {
                *stage = "script";
                require(
                    packages.contains(e["package_id"].as_str()?)
                        && e["linked_libs"] == json!([])
                        && e["linked_paths"] == json!([])
                        && e["env"] == json!([]),
                )?;
                scripts += 1;
            }
            "compiler-artifact" => {
                *stage = "artifact";
                let name = e["target"]["name"].as_str()?;
                if name == "core_pool_probe" {
                    continue;
                }
                require(
                    packages.contains(e["package_id"].as_str()?)
                        && (e["fresh"] == false || (full && finished == 1 && e["fresh"] == true)),
                )?;
                if name != "build-script-build" {
                    require(
                        recorded
                            .insert((name.replace('_', "-"), e["package_id"].as_str()?.to_owned())),
                    )?;
                }
                *stage = "filename";
                for value in e["filenames"].as_array()? {
                    let path = Path::new(value.as_str()?)
                        .strip_prefix(target)
                        .ok()?
                        .to_str()?
                        .replace('\\', "/");
                    require(member(&path))?;
                    required.insert(path);
                }
            }
            _ => return None,
        }
    }
    require(finished == (if full { 2 } else { 1 }) && recorded.is_empty() && scripts == 0)?;
    let mut found = Vec::new();
    let dirs: &[&str] = if target.join("debug/deps").try_exists().ok()? {
        &["deps", "build", ".fingerprint"]
    } else {
        &["build"]
    };
    for dir in dirs {
        walk(target, &target.join("debug").join(dir), &mut found, stage)?;
    }
    found.sort();
    let mut payload = Vec::new();
    let mut fields = Vec::new();
    let mut names = BTreeSet::new();
    for (_, sub, path) in found {
        *stage = "payload";
        require(names.insert(sub.to_ascii_lowercase()))?;
        required.remove(&sub);
        let f = fs::read(path).ok()?;
        if sub.contains("/fingerprint/output-") {
            // Keep only Cargo's empty unused-extern receipt, never a
            // compiler diagnostic or any reference to a private symbol.
            let record: Value = serde_json::from_slice(&f).ok()?;
            require(
                record
                    == json!({"$message_type":"unused_extern","lint_level":"force-warn","unused_extern_names":[]}),
            )?;
        }
        *stage = "size";
        require(((payload.len() + f.len()) as u64) < store::ITEM)?;
        fields.push((sub, f.len(), digest(&f)));
        payload.extend_from_slice(&f);
    }
    *stage = "manifest";
    require(required.is_empty())?;
    let mut out = serde_json::to_vec(&fields).ok()?;
    out.push(b'\n');
    out.append(&mut payload);
    Some(out)
}

pub(super) fn unpack(raw: &[u8], target: &Path, count: usize) -> Option<()> {
    let split = raw.iter().position(|b| *b == b'\n')?;
    require(split < 65536 && !target.try_exists().ok()?)?;
    let fields: Vec<(String, usize, String)> = serde_json::from_slice(&raw[..split]).ok()?;
    let mut rest = &raw[split + 1..];
    let mut unique = BTreeMap::new();
    // Verify the complete in-memory image before creating any writable copy.
    for (index, (s, n, h)) in fields.iter().enumerate() {
        require(count >= 8 || !(s.contains("serde_derive") || s.contains("serde-derive")))?;
        if count != FULL {
            let normalized = s.replace('_', "-").replace("serde-derive", "derive");
            require(!EXTRA.iter().any(|n| normalized.contains(n)))?;
        }
        require(member(s) && unique.insert(s.to_ascii_lowercase(), index).is_none())?;
        let data = rest.get(..*n)?;
        require(digest(data) == *h)?;
        rest = &rest[*n..];
    }
    require(!fields.is_empty() && rest.is_empty())?;
    let stage = target.with_file_name(".core-copy");
    fs::create_dir(&stage).ok()?;
    rest = &raw[split + 1..];
    // Preserve dependency order by ordinary writes. Never set mtimes.
    for (s, n, h) in fields {
        let path = stage.join(&s);
        storage::directory(path.parent()?, true).ok()?;
        let mut f = File::create_new(&path).ok()?;
        f.write_all(&rest[..n]).ok()?;
        #[cfg(unix)]
        if s.ends_with("/build-script-build")
            || s.ends_with("/out/build_script_build")
            || s.contains("/build_script_build-") && !s.ends_with(".d")
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o700)).ok()?;
        }
        drop(f);
        require(digest(fs::read(&path).ok()?) == h)?;
        rest = &rest[n..];
    }
    fs::rename(stage, target).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_known_dependency_units() {
        assert!(member("debug/deps/libsyn-abca123456789012.rlib"));
        assert!(member(
            "debug/build/syn/abca123456789012/out/libsyn-abca123456789012.rlib"
        ));
        assert!(member(
            "debug/build/serde_core/abca123456789012/run/out/private.rs"
        ));
        for name in [
            "debug/build/serde_core/abca123456789012/run/out/other.rs",
            "debug/build/serde_json/abca123456789012/run/out/private.rs",
            "debug/build/syn/abca123456789012/out/libevil-abca123456789012.rlib",
            "debug/build/syn/abca123456789012/out/libsyn-abca123456789011.rlib",
            "debug/build/syn/abca123456789012/run/stdout",
            "debug/build/evil/abca123456789012/fingerprint/invoked.timestamp",
            "debug/deps/libbusiness-abca123456789012.rlib",
            "debug/deps/libsyn-1111111111111111.rlib/../../../../outside",
            "Debug/deps/libsyn-1111111111111111.rlib",
            "debug/.fingerprint/syn-1111111111111111/output-warning",
            "debug/build/evil-1111111111111111/output",
            "debug/build/serde-1111111111111111/out/other.rs",
            "debug/build/serde-1111111111111111/link/private.rs",
            "debug/deps/libcore_verify-abca123456789012.rlib",
            "debug/deps/libinvoice_import-abca123456789012.rlib",
            "debug/deps/libsyn-abca123456789012.d:extra",
            "debug/deps/libsyn-abca123456789012.d\\path",
            "/debug/deps/libsyn-1111111111111111.rlib",
        ] {
            assert!(!member(name), "{name}");
        }
    }
}
