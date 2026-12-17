//! Cargo keys native artifacts by this wrapper path. Only unlink the
//! temporary symlink created by this invocation, never a pre-existing one.
use crate::{
    Error::{Blocked, Fault},
    Result,
};
use std::{
    fs::{self, File},
    path::{Path, PathBuf},
};

pub struct Channel {
    pub path: PathBuf,
    #[cfg(unix)]
    created: Option<(u64, u64)>,
    #[cfg(unix)]
    owned_dir: Option<PathBuf>,
    _lease: File,
}
#[cfg(unix)]
fn identity(path: &Path) -> Option<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    let m = fs::symlink_metadata(path).ok()?;
    if !m.is_symlink() || fs::read_link(path).ok()?.as_path() != Path::new("/usr/bin/env") {
        return None;
    }
    Some((m.dev(), m.ino()))
}
impl Channel {
    #[cfg(unix)]
    pub fn open(target: &Path, id: &str) -> Result<Self> {
        let dir = target.join("core/v1/native");
        let err = |_| Fault("NATIVE_CHANNEL");
        fs::create_dir_all(&dir).map_err(err)?;
        if dir.is_symlink() {
            return Err(Blocked("NATIVE_CHANNEL_DIRECTORY"));
        }
        let lease = File::open(&dir).map_err(err)?;
        lease.lock().map_err(err)?;
        // Multi-call implementations of env select their operation by argv[0].
        // Keep the basename and let Cargo key artifacts by the full snapshot path.
        let slot = dir.join(id);
        let owned_dir = match fs::create_dir(&slot) {
            Ok(()) => Some(slot.clone()),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                if !fs::symlink_metadata(&slot).is_ok_and(|m| m.is_dir()) {
                    return Err(Blocked("NATIVE_CHANNEL_DIRECTORY"));
                }
                None
            }
            Err(_) => return Err(Fault("NATIVE_CHANNEL")),
        };
        let path = slot.join("env");
        let new = match std::os::unix::fs::symlink("/usr/bin/env", &path) {
            Ok(()) => true,
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => false,
            _ => return Err(Fault("NATIVE_CHANNEL")),
        };
        let meta = identity(&path).ok_or(Blocked("NATIVE_CHANNEL_MISMATCH"))?;
        Ok(Self {
            path,
            created: new.then_some(meta),
            owned_dir,
            _lease: lease,
        })
    }
    #[cfg(not(unix))]
    pub fn open(_: &Path, _: &str) -> Result<Self> {
        Err(Blocked("NATIVE_CHANNEL_UNSUPPORTED"))
    }
}
#[cfg(unix)]
impl Drop for Channel {
    fn drop(&mut self) {
        if self.created.is_some()
            && identity(&self.path) == self.created
            && fs::remove_file(&self.path).is_err()
        {
            eprintln!("native channel retained");
        }
        if let Some(dir) = &self.owned_dir {
            // Non-recursive. Leave unexpected files and pre-existing directories alone.
            let _ = fs::remove_dir(dir);
        }
    }
}
