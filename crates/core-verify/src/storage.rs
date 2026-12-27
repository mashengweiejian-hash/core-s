//! Files shared by proof publication and counterexamples. The workspace and
//! local administrator remain trusted. Reject redirects even on cold reads.
use std::{
    fs::{self, File, Metadata},
    io::{self, ErrorKind, Write},
    path::{Component, Path},
    time::{SystemTime, UNIX_EPOCH},
};

pub fn redirected(meta: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        // Also covers junctions that are not Rust symlinks.
        meta.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        meta.is_symlink()
    }
}

/// Walk from the root. Never create a child before checking its parent.
pub fn directory(path: &Path, create: bool) -> io::Result<()> {
    if !path.is_absolute() || path.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(ErrorKind::InvalidInput.into());
    }
    let mut part = std::path::PathBuf::new();
    for c in path.components() {
        part.push(c);
        if !matches!(c, Component::Normal(_)) {
            continue;
        }
        let meta = match fs::symlink_metadata(&part) {
            Err(e) if create && e.kind() == ErrorKind::NotFound => match fs::create_dir(&part) {
                Err(e) if e.kind() != ErrorKind::AlreadyExists => return Err(e),
                _ => fs::symlink_metadata(&part)?,
            },
            other => other?,
        };
        if redirected(&meta) || !meta.is_dir() {
            return Err(ErrorKind::InvalidInput.into());
        }
    }
    Ok(())
}

/// Distinguish absent entries from broken links, directories and access errors.
pub fn regular(path: &Path) -> io::Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_file() && !redirected(&m) => Ok(true),
        Ok(_) => Err(ErrorKind::InvalidInput.into()),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e),
    }
}

pub fn lock(path: &Path) -> io::Result<File> {
    regular(path)?;
    let mut options = File::options();
    options.create(true).truncate(false).read(true).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // OPEN_REPARSE_POINT, share read/write but not delete while leased.
        options.custom_flags(0x0020_0000).share_mode(3);
    }
    let lock = options.open(path)?;
    if redirected(&lock.metadata()?) {
        return Err(ErrorKind::InvalidInput.into());
    }
    lock.lock()?;
    Ok(lock)
}

/// Stage and publish on one volume. Uncommitted stage files are never read.
/// Windows cannot sync a directory using File::open. Flush the regular file
/// first and close it before replacing the previous generation on NTFS.
pub fn publish(path: &Path, bytes: &[u8]) -> io::Result<()> {
    publish_staged(path, bytes, || {})
}

/// The observer can checkpoint the durable staging file before the atomic
/// rename. It is never given the file handle or its contents.
pub fn publish_staged(path: &Path, bytes: &[u8], staged: impl FnOnce()) -> io::Result<()> {
    let dir = path.parent().ok_or(ErrorKind::InvalidInput)?;
    directory(dir, true)?;
    regular(path)?;
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_nanos();
    let tmp = dir.join(format!("stage-{}-{nonce}.tmp", std::process::id()));
    let mut file = File::create_new(&tmp)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    drop(file);
    staged();
    if let Err(err) = fs::rename(&tmp, path) {
        let _ = fs::remove_file(&tmp);
        return Err(err);
    }
    #[cfg(unix)]
    File::open(dir)?.sync_all()?;
    Ok(())
}
