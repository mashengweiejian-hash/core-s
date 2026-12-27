//! Session-local identity fences. No paths or environment values are exported.
use core_engine::digest;
use core_verify::storage;
use std::{
    collections::BTreeMap,
    env, fs,
    path::{Path, PathBuf},
};

#[cfg(unix)]
fn token(_: &Path, m: &fs::Metadata) -> Option<String> {
    use std::os::unix::fs::MetadataExt;
    // ctime tracks inode changes independently of a caller-restored mtime.
    Some(format!(
        "{}:{}:{}:{}:{}:{}:{}",
        m.dev(),
        m.ino(),
        m.len(),
        m.ctime(),
        m.ctime_nsec(),
        m.mtime(),
        m.mtime_nsec()
    ))
}

#[cfg(windows)]
fn token(p: &Path, _: &fs::Metadata) -> Option<String> {
    use std::{
        ffi::c_void,
        os::windows::{fs::OpenOptionsExt, io::AsRawHandle},
    };
    #[repr(C)]
    #[derive(Default)]
    struct Basic {
        created: i64,
        access: i64,
        written: i64,
        changed: i64,
        attributes: u32,
    }
    #[repr(C)]
    #[derive(Default)]
    struct Id {
        volume: u64,
        file: [u8; 16],
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetFileInformationByHandleEx(
            h: *mut c_void,
            class: i32,
            data: *mut c_void,
            bytes: u32,
        ) -> i32;
    }
    // No concurrent writable file handle while obtaining both identities.
    let f = fs::File::options()
        .read(true)
        .share_mode(1)
        .custom_flags(0x0020_0000)
        .open(p)
        .ok()?;
    let m = f.metadata().ok()?;
    if storage::redirected(&m) {
        return None;
    }
    let mut basic = Basic::default();
    let mut id = Id::default();
    // SAFETY: FileBasicInfo and FileIdInfo use the shown repr(C) layouts.
    // The live handle and both initialized buffers outlive the calls.
    let ok = unsafe {
        GetFileInformationByHandleEx(
            f.as_raw_handle(),
            0,
            std::ptr::from_mut(&mut basic).cast(),
            std::mem::size_of::<Basic>() as u32,
        ) != 0
            && GetFileInformationByHandleEx(
                f.as_raw_handle(),
                18,
                std::ptr::from_mut(&mut id).cast(),
                std::mem::size_of::<Id>() as u32,
            ) != 0
    };
    (ok && basic.changed != 0 && id.file != [0; 16]).then(|| {
        format!(
            "{}:{:?}:{}:{}:{}:{}",
            id.volume,
            id.file,
            basic.created,
            basic.changed,
            basic.written,
            m.len()
        )
    })
}

pub(super) fn file(p: &Path) -> Option<String> {
    let m = fs::symlink_metadata(p).ok()?;
    if !m.is_file() || storage::redirected(&m) {
        return None;
    }
    let id = token(p, &m)?;
    Some(digest(format!(
        "{}:{id}",
        digest(p.as_os_str().as_encoded_bytes())
    )))
}

fn binary(name: &str, key: &str) -> Option<PathBuf> {
    let path = PathBuf::from(env::var_os(key)?);
    if !path.is_absolute()
        || path.file_name()? != std::ffi::OsStr::new(&format!("{name}{}", env::consts::EXE_SUFFIX))
    {
        return None;
    }
    storage::directory(path.parent()?, false).ok()?;
    Some(path)
}

// Limit reuse to the direct host binaries of a single installed rustup
// toolchain. No attempt to reverse-engineer shim selection or wrappers.
pub(crate) fn tools() -> Option<String> {
    let cargo = binary("cargo", "CARGO")?;
    let rustc = binary("rustc", "RUSTC")?;
    let bin = rustc.parent()?;
    let sys = bin.parent()?;
    let rustup = PathBuf::from(env::var_os("RUSTUP_HOME")?);
    if cargo.parent()? != bin
        || !bin.ends_with("bin")
        || !rustup.is_absolute()
        || sys.parent()? != rustup.join("toolchains")
        || !sys.file_name()?.to_str()?.starts_with("stable-")
        || !sys
            .join("lib/rustlib/multirust-channel-manifest.toml")
            .is_file()
        || [
            "RUSTC_WRAPPER",
            "RUSTC_WORKSPACE_WRAPPER",
            "RUSTC_BOOTSTRAP",
            "CARGO_BUILD_RUSTC",
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
        ]
        .iter()
        .any(|k| env::var_os(k).is_some_and(|s| !s.is_empty()))
    {
        return None;
    }
    let mut files = BTreeMap::new();
    let manifest = sys.join("lib/rustlib/multirust-channel-manifest.toml");
    for p in [&cargo, &rustc, &manifest] {
        files.insert(p.clone(), file(p)?);
    }
    // Include dynamically loaded compiler components, not just the rustc stub.
    for d in [bin.to_path_buf(), sys.join("lib")] {
        for e in fs::read_dir(d).ok()? {
            let p = e.ok()?.path();
            let name = p.file_name()?.to_str()?;
            if name.ends_with(".dylib")
                || name.contains(".so")
                || name.to_ascii_lowercase().ends_with(".dll")
            {
                let real = p.canonicalize().ok()?;
                files.insert(p, file(&real)?);
            }
        }
    }
    if !files.keys().any(|p| {
        p.file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .contains("rustc_driver")
    }) {
        return None;
    }
    let environment: BTreeMap<_, _> = env::vars_os()
        .map(|(k, v)| (digest(k.as_encoded_bytes()), digest(v.as_encoded_bytes())))
        .collect();
    Some(digest(serde_json::to_vec(&(files, environment)).ok()?))
}
