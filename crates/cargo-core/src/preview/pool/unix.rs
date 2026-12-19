use super::*;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};

pub(super) fn directory(path: &Path) -> Option<()> {
    let mut builder = fs::DirBuilder::new();
    builder.mode(0o700);
    if let Err(err) = builder.create(path) {
        require(err.kind() == std::io::ErrorKind::AlreadyExists)?;
    }
    storage::directory(path, false).ok()?;
    let info = fs::symlink_metadata(path).ok()?;
    require(info.uid() == user()? && info.mode() & 0o777 == 0o700)
}

fn user() -> Option<u32> {
    static UID: std::sync::OnceLock<Option<u32>> = std::sync::OnceLock::new();
    *UID.get_or_init(|| {
        let out = std::process::Command::new("/usr/bin/id")
            .arg("-u")
            .output()
            .ok()?;
        require(out.status.success())?;
        std::str::from_utf8(&out.stdout).ok()?.trim().parse().ok()
    })
}

pub(super) fn record(file: &File, sealed: bool) -> Option<String> {
    let info = file.metadata().ok()?;
    let mode = if sealed { 0o400 } else { 0o600 };
    require(
        info.is_file() && info.nlink() == 1 && info.uid() == user()? && info.mode() & 0o777 == mode,
    )?;
    Some(format!("{}-{}", info.dev(), info.ino()))
}

pub(super) fn open(path: &Path, create: bool) -> Option<File> {
    let mut opt = File::options();
    opt.read(true).write(create).create_new(create).mode(0o600);
    opt.open(path).ok()
}

pub(super) fn seal(file: &File) -> Option<()> {
    file.set_permissions(fs::Permissions::from_mode(0o400)).ok()
}

pub(super) fn remove(path: &Path) -> Option<()> {
    fs::remove_file(path).ok()
}
