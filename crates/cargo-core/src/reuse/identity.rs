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

pub(super) struct Tools {
    pub stamp: String,
    files: BTreeMap<PathBuf, String>,
}

impl Tools {
    // Workers share only the previous private session observation. A changed
    // file ID or change time invalidates the entire set, even on A -> B -> A.
    pub fn bind(self, memo: &mut serde_json::Value) -> Option<String> {
        if memo["stamp"] == self.stamp {
            return Some(memo["hash"].as_str()?.to_owned());
        }
        let mut hashes = Vec::with_capacity(self.files.len());
        for (path, id) in &self.files {
            hashes.push(digest(fs::read(path).ok()?));
            if file(path)? != *id {
                return None;
            }
        }
        let hash = digest(serde_json::to_vec(&(&self.stamp, hashes)).ok()?);
        *memo = serde_json::json!({"stamp": self.stamp, "hash": hash});
        Some(hash)
    }
}

fn selected(path: &std::ffi::OsStr, name: &str) -> Option<PathBuf> {
    let image = format!("{name}{}", env::consts::EXE_SUFFIX);
    for dir in env::split_paths(path) {
        if !dir.is_absolute() {
            return None;
        }
        let p = dir.join(&image);
        let m = match fs::symlink_metadata(&p) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            m => m.ok()?,
        };
        if storage::redirected(&m) || !m.is_file() {
            return None;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if m.permissions().mode() & 0o111 == 0 {
                return None;
            }
        }
        return Some(p);
    }
    None
}

fn channel() -> Option<String> {
    let suffix = match env::consts::OS {
        "linux" => "unknown-linux-gnu",
        "macos" => "apple-darwin",
        "windows" => "pc-windows-msvc",
        _ => return None,
    };
    Some(format!("stable-{}-{suffix}", env::consts::ARCH))
}

fn direct(
    home: &Path,
    path: &std::ffi::OsStr,
    get: impl Fn(&str) -> Option<std::ffi::OsString>,
) -> Option<[PathBuf; 3]> {
    let channel = channel()?;
    if !home.is_absolute()
        || get("RUSTUP_TOOLCHAIN").is_some_and(|v| v != "stable" && v != channel.as_str())
        || [
            "RUSTC",
            "RUSTC_WRAPPER",
            "RUSTC_WORKSPACE_WRAPPER",
            "RUSTC_BOOTSTRAP",
            "RUSTFLAGS",
            "CARGO_ENCODED_RUSTFLAGS",
            "CARGO_BUILD_RUSTC",
            "CARGO_BUILD_RUSTC_WRAPPER",
            "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
        ]
        .iter()
        .any(|k| get(k).is_some())
    {
        return None;
    }
    let sys = home.join("toolchains").join(channel);
    let bin = sys.join("bin");
    let cargo = selected(path, "cargo")?;
    let rustc = selected(path, "rustc")?;
    if cargo.parent()? != bin
        || rustc.parent()? != bin
        || get("CARGO").is_some_and(|v| Path::new(&v) != cargo)
    {
        return None;
    }
    storage::directory(&bin, false).ok()?;
    let lib = sys.join("lib/rustlib");
    storage::directory(&lib, false).ok()?;
    let manifest = lib.join("multirust-channel-manifest.toml");
    storage::regular(&manifest)
        .ok()?
        .then_some([cargo, rustc, manifest])
}

pub(super) fn tools() -> Option<Tools> {
    let home = PathBuf::from(env::var_os("RUSTUP_HOME")?);
    let paths = direct(&home, &env::var_os("PATH")?, |k| env::var_os(k))?;
    let bin = paths[0].parent()?;
    let mut files = BTreeMap::new();
    for p in &paths {
        files.insert(p.clone(), file(p)?);
    }
    let mut aliases = BTreeMap::new();
    for d in [bin.to_path_buf(), bin.parent()?.join("lib")] {
        for e in fs::read_dir(&d).ok()? {
            let p = e.ok()?.path();
            let name = p.file_name()?.to_str()?;
            if name.ends_with(".dylib")
                || name.contains(".so")
                || name.to_ascii_lowercase().ends_with(".dll")
            {
                let real = p.canonicalize().ok()?;
                if real.parent()? != d.canonicalize().ok()? {
                    return None;
                }
                files.insert(real.clone(), file(&real)?);
                if p.is_symlink() {
                    aliases.insert(p, real);
                }
            }
        }
    }
    if !files.keys().any(|p| {
        p.file_name()
            .is_some_and(|name| name.to_string_lossy().contains("rustc_driver"))
    }) {
        return None;
    }
    let environment: BTreeMap<_, _> = env::vars_os()
        .map(|(k, v)| (digest(k.as_encoded_bytes()), digest(v.as_encoded_bytes())))
        .collect();
    let stamp = digest(serde_json::to_vec(&(&files, aliases, environment)).ok()?);
    Some(Tools { stamp, files })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;

    #[test]
    fn stable_pair_requires_the_first_direct_tools_and_no_override() {
        let home = env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("reuse-{}", std::process::id()));
        fs::create_dir(&home).unwrap();
        let sys = home.join("toolchains").join(channel().unwrap());
        let bin = sys.join("bin");
        let alt = home.join("other");
        let lib = sys.join("lib/rustlib");
        for d in [&bin, &alt, &lib] {
            fs::create_dir_all(d).unwrap();
        }
        let path = env::join_paths([&bin, &alt]).unwrap();
        let manifest = lib.join("multirust-channel-manifest.toml");
        let cargo = bin.join(format!("cargo{}", env::consts::EXE_SUFFIX));
        let rustc = bin.join(format!("rustc{}", env::consts::EXE_SUFFIX));
        for exe in [&cargo, &rustc] {
            fs::write(exe, b"first").unwrap();
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(exe, fs::Permissions::from_mode(0o700)).unwrap();
            }
        }
        assert!(direct(&home, &path, |_| None).is_none());
        fs::write(&manifest, b"manifest").unwrap();
        let clean = |k: &str| (k == "CARGO").then(|| cargo.as_os_str().to_owned());
        assert_eq!(direct(&home, &path, clean).unwrap()[1], rustc);
        assert!(direct(&home, &path, |_| None).is_some());
        for key in [
            "RUSTC",
            "RUSTFLAGS",
            "RUSTC_WRAPPER",
            "RUSTC_WORKSPACE_WRAPPER",
            "RUSTUP_TOOLCHAIN",
            "CARGO",
            "CARGO_BUILD_RUSTC",
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
        ] {
            assert!(
                direct(&home, &path, |k| (k == key)
                    .then(|| OsString::from("other")))
                .is_none(),
                "{key}"
            );
        }
        let shadow = alt.join(rustc.file_name().unwrap());
        fs::copy(&rustc, &shadow).unwrap();
        assert!(direct(&home, &env::join_paths([&alt, &bin]).unwrap(), clean).is_none());
        let original_time = fs::metadata(&rustc).unwrap().modified().unwrap();
        let original = file(&rustc).unwrap();
        let observe = || {
            let stamp = file(&rustc).unwrap();
            Tools {
                files: BTreeMap::from([(rustc.clone(), stamp.clone())]),
                stamp,
            }
        };
        let mut memo = serde_json::Value::Null;
        let first = observe().bind(&mut memo).unwrap();
        assert_eq!(observe().bind(&mut memo).unwrap(), first);
        let observed = observe();
        fs::write(&shadow, b"other").unwrap();
        fs::File::options()
            .write(true)
            .open(&shadow)
            .unwrap()
            .set_modified(original_time)
            .unwrap();
        fs::remove_file(&rustc).unwrap();
        fs::rename(&shadow, &rustc).unwrap();
        assert_ne!(original, file(&rustc).unwrap());
        assert!(observed.bind(&mut serde_json::Value::Null).is_none());
        assert_ne!(first, observe().bind(&mut memo).unwrap());
        #[cfg(unix)]
        {
            fs::rename(&rustc, &shadow).unwrap();
            std::os::unix::fs::symlink(&shadow, &rustc).unwrap();
            assert!(direct(&home, &path, clean).is_none());
        }
        fs::remove_dir_all(home).unwrap();
    }
}
