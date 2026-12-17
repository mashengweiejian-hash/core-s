//! Cargo uses normal drive paths whereas canonicalize returns a verbatim
//! Windows path. Accept only this spelling difference, not arbitrary aliases.
use std::path::Path;

#[cfg(windows)]
fn drive(path: &Path) -> Option<(u8, &Path)> {
    use std::path::{Component, Prefix};
    let mut parts = path.components();
    let Component::Prefix(prefix) = parts.next()? else {
        return None;
    };
    let (Prefix::Disk(d) | Prefix::VerbatimDisk(d)) = prefix.kind() else {
        return None;
    };
    if !matches!(parts.next(), Some(Component::RootDir)) {
        return None;
    }
    Some((d.to_ascii_uppercase(), parts.as_path()))
}

pub fn source_path(path: &Path) -> bool {
    let Ok(resolved) = path.canonicalize() else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        let Some(expected) = drive(path) else {
            return false;
        };
        if drive(&resolved) != Some(expected) {
            return false;
        }
        path.ancestors()
            .filter(|p| p.is_absolute())
            .all(|p| std::fs::symlink_metadata(p).is_ok_and(|m| m.file_attributes() & 0x400 == 0))
    }
    #[cfg(not(windows))]
    {
        resolved == path
    }
}
