//! Admission before opening Cargo. Client permission names one physical root.
//! It never grants an enclosing workspace, a repository-selected tool or a
//! second workspace through a path dependency.
use super::{inputs, location};
use std::{fs, io, path::Path};

fn absent(p: &Path) -> bool {
    matches!(p.symlink_metadata(),Err(e) if e.kind()==io::ErrorKind::NotFound)
}

pub(in crate::serve) fn allowed(root: &Path, rules: Option<&str>, receipts: bool) -> bool {
    let declared = receipts && rules == Some("v1.0");
    if !location::safe(root) || !inputs::root_ok(root) {
        return false;
    }
    for base in root.ancestors() {
        if [
            ".cargo/config",
            ".cargo/config.toml",
            "rust-toolchain",
            "rust-toolchain.toml",
        ]
        .iter()
        .any(|name| !(declared && *name == "rust-toolchain.toml") && !absent(&base.join(name)))
        {
            return false;
        }
        if base != root && !absent(&base.join("Cargo.toml")) {
            // Do not turn a grant on one member into a grant on its parent.
            let Some(manifest) = manifest(root) else {
                return false;
            };
            if manifest.get("workspace").is_none() {
                return false;
            }
        }
    }
    tree(root, root, 0)
}

fn manifest(dir: &Path) -> Option<toml::Value> {
    let file = dir.join("Cargo.toml");
    if !location::safe(&file) {
        return None;
    }
    fs::read_to_string(file).ok()?.parse().ok()
}

fn tree(dir: &Path, root: &Path, depth: usize) -> bool {
    if depth > 64 {
        return false;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return false;
    };
    for entry in entries {
        let Ok(entry) = entry else { return false };
        let path = entry.path();
        if dir == root && (path.ends_with("target") || path.ends_with(".git")) {
            continue;
        }
        let Ok(meta) = path.symlink_metadata() else {
            return false;
        };
        if core_verify::storage::redirected(&meta) {
            return false;
        }
        if meta.is_dir() {
            if !tree(&path, root, depth + 1) {
                return false;
            }
        } else if !meta.is_file()
            || (entry
                .file_name()
                .to_str()
                .is_some_and(|n| n.eq_ignore_ascii_case("Cargo.toml"))
                && !manifest(dir).is_some_and(|v| confined(&v, dir, root, "")))
        {
            return false;
        }
    }
    true
}

fn confined(v: &toml::Value, dir: &Path, root: &Path, name: &str) -> bool {
    if let Some(list) = v.as_array() {
        return list.iter().all(|x| confined(x, dir, root, name));
    }
    if let Some(obj) = v.as_table() {
        return obj.iter().all(|(k, x)| {
            if k == "path" && name == "core-contracts" {
                let Some(s) = x.as_str() else { return false };
                // The only external path exception is the engine's pinned SDK pair.
                if let Ok(p) = dir.join(s).canonicalize() {
                    return crate::trust::source_sdk(&p).is_ok();
                }
                return false;
            }
            confined(x, dir, root, k)
        });
    }
    if let Some(s) = v.as_str() {
        if matches!(name, "git" | "workspace") {
            return false;
        }
        if matches!(
            name,
            "members" | "default-members" | "path" | "build" | "readme" | "license-file"
        ) {
            // Cargo paths may name a sibling, but never an unscanned tree.
            if s.contains([':', '\\', '*', '?', '[', ']']) || s.starts_with('/') {
                return false;
            }
            let mut here = dir.to_path_buf();
            for part in s.split('/') {
                match part {
                    "" | "." => (),
                    ".." if here != root => {
                        here.pop();
                    }
                    ".." => return false,
                    _ if part.eq_ignore_ascii_case(".git")
                        || part.eq_ignore_ascii_case("target") =>
                    {
                        return false
                    }
                    _ => here.push(part),
                }
            }
            return here.starts_with(root);
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn include_only_scanned_workspace_members() {
        let root = Path::new("workspace");
        for name in ["members", "path", "build", "default-members"] {
            for (s, ok) in [
                ("../peer", true),
                ("../../other", false),
                ("../target/tmp", false),
                ("../.git/ignored", false),
                ("../*", false),
                ("/external", false),
            ] {
                assert_eq!(
                    confined(
                        &toml::Value::String(s.into()),
                        &root.join("one"),
                        root,
                        name
                    ),
                    ok
                );
            }
        }
    }
}
