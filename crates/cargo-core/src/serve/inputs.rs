//! Read-only publication fence. Never run Cargo on a lookup. The worker
//! additionally binds the exact sources, text includes and SDK pins used by L1.
use super::wire::{DENIED, STALE};
use crate::{project::Project, snapshot::Snapshot};
use core_engine::digest;
use core_verify::storage;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, Ordering},
};

// Bind the server to the executable selected at launch. A rebuild at
// the same path must not silently change the worker between requests.
// Compare the same OS identity as the worker, including Windows volume,
// file id and change time. If it cannot be established, fail closed.
pub fn same_image() -> bool {
    static ORIGINAL: std::sync::OnceLock<Option<String>> = std::sync::OnceLock::new();
    static CHANGED: AtomicBool = AtomicBool::new(false);
    let first = ORIGINAL.get_or_init(crate::reuse::image_stamp);
    if first.is_none() || first != &crate::reuse::image_stamp() {
        CHANGED.store(true, Ordering::Release);
    }
    !CHANGED.load(Ordering::Acquire)
}

pub fn root_ok(root: &Path) -> bool {
    root.is_absolute()
        && root.parent().is_some()
        && core_engine::source_path(root)
        && storage::regular(&root.join("Cargo.toml")).unwrap_or(false)
        && match fs::symlink_metadata(root.join("target")) {
            Ok(m) => m.is_dir() && !storage::redirected(&m),
            Err(e) => e.kind() == io::ErrorKind::NotFound,
        }
}
pub fn overlaps(a: &Path, b: &Path) -> bool {
    // Compare canonical ancestors as well as component spelling (case aliases on
    // a case-insensitive volume must not create independent write domains).
    let same = |p: &Path, q: &Path| {
        p == q
            || crate::paths::same_dir(p, q)
            || matches!((p.canonicalize(),q.canonicalize()),(Ok(x),Ok(y)) if x==y)
    };
    a.ancestors().any(|p| same(p, b)) || b.ancestors().any(|p| same(p, a))
}
fn file(p: &Path) -> Result<String, i32> {
    if !storage::regular(p).unwrap_or(false) || !core_engine::source_path(p) {
        return Err(STALE);
    }
    fs::read(p).map(digest).map_err(|_| STALE)
}
fn collect(
    dir: &Path,
    root: &Path,
    files: &mut BTreeMap<PathBuf, String>,
    depth: usize,
    stop: &AtomicBool,
) -> Result<(), i32> {
    if depth > 64 {
        return Err(DENIED);
    }
    for item in fs::read_dir(dir).map_err(|_| STALE)? {
        if stop.load(Ordering::Acquire) {
            return Err(STALE);
        }
        let p = item.map_err(|_| STALE)?.path();
        if dir == root && (p.ends_with("target") || p.ends_with(".git")) {
            continue;
        }
        let m = p.symlink_metadata().map_err(|_| STALE)?;
        if storage::redirected(&m) || p.to_str().is_none() {
            return Err(STALE);
        }
        if m.is_dir() {
            collect(&p, root, files, depth + 1, stop)?
        } else if m.is_file() {
            files.insert(p.clone(), file(&p)?);
        } else {
            return Err(STALE);
        }
    }
    Ok(())
}
pub fn stamp(root: &Path, stop: &AtomicBool) -> Result<String, i32> {
    if !same_image() || !root_ok(root) {
        return Err(STALE);
    }
    let mut files = BTreeMap::new();
    collect(root, root, &mut files, 0, stop)?;
    let home = crate::reuse::cargo_home(root).ok_or(STALE)?;
    for base in root.ancestors().map(|p| p.join(".cargo")).chain([home]) {
        for name in ["config", "config.toml"] {
            let path = base.join(name);
            if storage::regular(&path).map_err(|_| STALE)? {
                files.insert(path.clone(), file(&path)?);
            }
        }
    }
    // Bind file identity and change time as well as bytes. Restoring a
    // declaration while an editor request is in flight cannot revive it.
    for base in root.ancestors() {
        for name in ["rust-toolchain", "rust-toolchain.toml"] {
            let path = base.join(name);
            if storage::regular(&path).map_err(|_| STALE)? {
                let stamp = crate::reuse::file_stamp(&path).ok_or(STALE)?;
                files.insert(path.clone(), digest(format!("{}:{stamp}", file(&path)?)));
            }
        }
    }
    Ok(digest(
        serde_json::to_vec(&(files, crate::reuse::tool_stamp(root).ok_or(STALE)?))
            .map_err(|_| STALE)?,
    ))
}

pub(crate) fn pins(project: &Project, s: &Snapshot) -> crate::Result<Value> {
    let mut files = s.sources.clone();
    files.extend(s.libs.clone());
    for path in &project.pinned {
        let hash = file(path).map_err(|_| crate::Error::Blocked("STALE"))?;
        files.insert(path.clone(), hash);
    }
    let mut pins = json!(files);
    if let Some(policy) = &project.policy {
        pins["$boundary-policy"] = policy.display_pin.clone();
    }
    Ok(pins)
}

pub fn display_fresh(pins: &Value) -> bool {
    pins.get("$boundary-policy")
        .is_none_or(crate::governance::current_display)
}

pub fn fresh(pins: &Value, stop: &AtomicBool) -> bool {
    pins.as_object().is_some_and(|files| {
        files.iter().all(|(p, h)| {
            !stop.load(Ordering::Acquire)
                && if p == "$boundary-policy" {
                    display_fresh(pins)
                } else {
                    file(Path::new(p)).is_ok_and(|d| d == *h)
                }
        })
    })
}
