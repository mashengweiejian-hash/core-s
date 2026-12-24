//! Cargo and getcwd can name the same macOS directory through two volume
//! entrances. Never rewrite Cargo IDs, grants, snapshots or lease keys.
use std::path::Path;

#[cfg(target_os = "macos")]
fn identity(p: &Path) -> Option<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    let m = p.symlink_metadata().ok()?;
    (!m.is_symlink()).then(|| (m.dev(), m.ino()))
}

/// Keep the engine's direct-path check, including for the leaf. Only the two
/// OS-owned temporary directory prefixes can be translated before this check.
pub(crate) fn direct(p: &Path) -> bool {
    #[cfg(not(target_os = "macos"))]
    {
        core_engine::source_path(p)
    }
    #[cfg(target_os = "macos")]
    {
        if core_engine::source_path(p) {
            return true;
        }
        use std::os::unix::fs::MetadataExt;
        for prefix in [Path::new("/var"), Path::new("/tmp")] {
            let Ok(tail) = p.strip_prefix(prefix) else {
                continue;
            };
            let physical = Path::new("/private").join(prefix.file_name().unwrap());
            let dst = physical.join(tail);
            return !tail.as_os_str().is_empty()
                && prefix
                    .symlink_metadata()
                    .is_ok_and(|m| m.uid() == 0 && m.is_symlink())
                && prefix
                    .read_link()
                    .is_ok_and(|link| Path::new("/").join(link) == physical)
                && core_engine::source_path(&dst)
                && identity(p).is_some_and(|id| Some(id) == identity(&dst));
        }
        false
    }
}

pub(crate) fn same_dir(a: &Path, b: &Path) -> bool {
    #[cfg(not(target_os = "macos"))]
    {
        a == b
    }
    #[cfg(target_os = "macos")]
    {
        if a == b {
            return true;
        }
        if a.is_absolute()
            && b.is_absolute()
            && a.is_dir()
            && identity(a).is_some_and(|id| Some(id) == identity(b))
        {
            return direct(a) && direct(b);
        }
        false
    }
}

/// Device/inode alone would also accept another hard link to the source.
pub(crate) fn source(actual: Option<&str>, expected: &Path) -> bool {
    let Some(actual) = actual.map(Path::new) else {
        return false;
    };
    #[cfg(not(target_os = "macos"))]
    {
        actual == expected
    }
    #[cfg(target_os = "macos")]
    {
        if actual == expected {
            return true;
        }
        if actual.file_name() == expected.file_name()
            && actual
                .parent()
                .zip(expected.parent())
                .is_some_and(|(a, b)| same_dir(a, b))
            && actual.is_file()
            && direct(actual)
            && direct(expected)
        {
            return identity(actual).is_some_and(|id| Some(id) == identity(expected));
        }
        false
    }
}

/// Only strip a directory prefix, never a lexical '..' or a redirected alias.
pub(crate) fn relative<'a>(p: &'a Path, base: &Path) -> Option<&'a Path> {
    if let Ok(rel) = p.strip_prefix(base) {
        return Some(rel);
    }
    #[cfg(target_os = "macos")]
    if p.is_absolute()
        && base.is_absolute()
        && !p.components().any(|c| c == std::path::Component::ParentDir)
    {
        let prefix = p.ancestors().find(|a| same_dir(a, base))?;
        return p.strip_prefix(prefix).ok();
    }
    None
}

/// Keep all member files under the spelling that the engine indexes. Original
/// package IDs and raw metadata are still part of the graph fingerprint.
pub(crate) fn anchor(p: &Path, root: &Path) -> std::path::PathBuf {
    #[cfg(target_os = "macos")]
    if !p.starts_with(root) {
        if let Some(rel) = relative(p, root) {
            let candidate = root.join(rel);
            if source(p.to_str(), &candidate) {
                return candidate;
            }
        }
    }
    #[cfg(not(target_os = "macos"))]
    let _ = root;
    p.to_owned()
}

/// For exclusions only. A physical match must also block access even if the
/// supplied path is indirect. Preserve the lexical check for absent targets.
pub(crate) fn inside(p: &Path, base: &Path) -> bool {
    #[cfg(not(target_os = "macos"))]
    {
        p.starts_with(base)
    }
    #[cfg(target_os = "macos")]
    {
        if p.starts_with(base) {
            return true;
        }
        if p.is_absolute() && base.is_absolute() {
            use std::os::unix::fs::MetadataExt;
            if let Ok(b) = base.metadata() {
                return p.ancestors().any(|a| {
                    a.metadata()
                        .is_ok_and(|m| m.dev() == b.dev() && m.ino() == b.ino())
                });
            }
        }
        false
    }
}

#[cfg(test)]
mod tests;
