//! Single commit point: stage and sync a sibling, revalidate under an exclusive
//! lock, then replace. No user bytes are truncated or restored over a new edit.
use super::*;
use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, Write};

struct Stage {
    path: PathBuf,
    pending: bool,
}
impl Drop for Stage {
    fn drop(&mut self) {
        if self.pending {
            let _ = fs::remove_file(&self.path);
        }
    }
}

fn unchanged(file: &mut File, path: &Path, old: &str) -> Result<()> {
    let changed = || Blocked("MANIFEST_CHANGED");
    if !core_engine::source_path(path) {
        return Err(changed());
    }
    let a = file.metadata().map_err(|_| changed())?;
    let b = path.symlink_metadata().map_err(|_| changed())?;
    if !b.is_file()
        || a.len() != b.len()
        || a.modified().ok() != b.modified().ok()
        || a.created().ok() != b.created().ok()
        || b.permissions().readonly()
    {
        return Err(changed());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if a.dev() != b.dev() || a.ino() != b.ino() || b.nlink() != 1 {
            return Err(changed());
        }
    }
    let mut bytes = String::new();
    file.rewind()
        .and_then(|_| file.read_to_string(&mut bytes))
        .map_err(|_| changed())?;
    if old != bytes {
        return Err(changed());
    }
    Ok(())
}

pub(super) fn commit(
    path: &Path,
    old: &str,
    patch: &str,
    validate: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let dir = path.parent().ok_or(Blocked("MANIFEST_PATH"))?;
    for p in [path, dir] {
        let m = p.symlink_metadata().map_err(|_| Blocked("MANIFEST_PATH"))?;
        if m.permissions().readonly() || !core_engine::source_path(p) {
            return Err(Blocked("READ_ONLY_OR_ALIAS"));
        }
    }
    let mut file = OpenOptions::new()
        .read(true)
        .write(true)
        .open(path)
        .map_err(|_| Blocked("MANIFEST_READ_ONLY"))?;
    file.try_lock().map_err(|_| Blocked("MANIFEST_BUSY"))?;
    unchanged(&mut file, path, old)?;
    let fail = |_| Blocked("STAGE_FAILED");
    let tmp = dir.join(".core-init.pending");
    let mut options = OpenOptions::new();
    options.create_new(true).write(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut output = options.open(&tmp).map_err(fail)?;
    let mut stage = Stage {
        path: tmp,
        pending: true,
    };
    // Close the staged handle before cleanup on every platform.
    let mut write = || -> std::io::Result<()> {
        output.write_all(old.as_bytes())?;
        output.write_all(patch.as_bytes())?;
        output.set_permissions(file.metadata()?.permissions())?;
        output.sync_all()
    };
    let result = write();
    drop(output);
    result.map_err(fail)?;
    validate()?;
    let staged = manifest::read(&stage.path)?;
    if staged.strip_prefix(old) != Some(patch) {
        return Err(Blocked("STAGE_CHANGED"));
    }
    unchanged(&mut file, path, old)?;
    // Windows may deny a replace with an open destination handle.
    // The exclusive sibling reservation still serializes all initializers.
    #[cfg(windows)]
    drop(file);
    fs::rename(&stage.path, path).map_err(|_| Blocked("COMMIT_FAILED"))?;
    stage.pending = false;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn aborted_stage_and_writer_contention() {
        let d = std::env::temp_dir().join(format!("init-stage-{}", std::process::id()));
        fs::create_dir(&d).unwrap();
        let d = d.canonicalize().unwrap();
        let p = d.join("Cargo.toml");
        fs::write(&p, "old").unwrap();
        assert!(matches!(
            commit(&p, "old", "+sdk", || Err(Blocked("INTERRUPTED"))),
            Err(Blocked("INTERRUPTED"))
        ));
        assert_eq!(fs::read(&p).unwrap(), b"old");
        let f = File::open(&p).unwrap();
        f.lock().unwrap();
        assert!(matches!(
            commit(&p, "old", "+sdk", || Ok(())),
            Err(Blocked("MANIFEST_BUSY"))
        ));
        drop(f);
        // A non-cooperating editor can replace the path even under a file lock.
        assert!(commit(&p, "old", "+sdk", || {
            let n = d.join("editor");
            fs::write(&n, "user edit").unwrap();
            let moved = d.join("previous");
            fs::rename(&p, &moved).unwrap();
            fs::rename(n, &p).unwrap();
            Ok(())
        })
        .is_err());
        assert_eq!(fs::read(&p).unwrap(), b"user edit");
        fs::remove_file(d.join("previous")).unwrap();
        assert_eq!(fs::read_dir(&d).unwrap().count(), 1);
        fs::remove_file(p).unwrap();
        fs::remove_dir(d).unwrap();
    }
}
