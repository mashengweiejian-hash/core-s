//! A private copy of this CLI serves as a transparent rustc workspace
//! wrapper. Cargo keys artifacts by its full path, including the snapshot.
use crate::{
    Error::{Blocked, Fault},
    Result,
};
use core_verify::storage;
use std::{
    env,
    fs::{self, File},
    io,
    os::windows::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    process::{self, Command},
};

const NAME: &str = "core-rustc.exe";
const DRIVER: &str = "CORE_S_WRAPPER_DRIVER";
const DIR_FLAGS: u32 = 0x0200_0000 | 0x0020_0000; // BACKUP_SEMANTICS | OPEN_REPARSE_POINT

pub fn compiler() -> Result<PathBuf> {
    let requested = PathBuf::from(env::var_os("RUSTC").unwrap_or_else(|| "rustc".into()));
    if requested.is_absolute() && requested.is_file() {
        return Ok(requested);
    }
    if requested != Path::new("rustc") && requested != Path::new("rustc.exe") {
        return Err(Blocked("UNVERIFIED_COMPILER_CONFIG"));
    }
    // Never use the workspace or the wrapper directory as an implicit search root.
    env::split_paths(&env::var_os("PATH").unwrap_or_default())
        .filter(|p| p.is_absolute())
        .map(|p| p.join("rustc.exe"))
        .find(|p| p.is_file())
        .ok_or(Fault("TOOLCHAIN"))
}

pub fn dispatch() {
    let Ok(exe) = env::current_exe() else {
        process::exit(3)
    };
    if exe.file_name() != Some(NAME.as_ref()) {
        return;
    }
    let mut args = env::args_os().skip(1);
    let Some(driver) = args.next().map(PathBuf::from) else {
        process::exit(3)
    };
    if !driver.is_absolute()
        || env::var_os(DRIVER).as_deref() != Some(driver.as_os_str())
        || driver.file_name() != Some("rustc.exe".as_ref())
        || env::var_os("RUSTC").as_deref() != Some(driver.as_os_str())
    {
        process::exit(3);
    }
    let status = Command::new(driver)
        .args(args)
        .env_remove(DRIVER)
        .env_remove("RUSTC_WORKSPACE_WRAPPER")
        .status();
    process::exit(status.ok().and_then(|s| s.code()).unwrap_or(3));
}

pub struct Channel {
    path: PathBuf,
    compiler: PathBuf,
    image: Option<File>,
    slot: Option<File>,
    _lease: File,
}

fn io_err(_: io::Error) -> crate::Error {
    Fault("NATIVE_CHANNEL")
}

impl Channel {
    pub fn open(target: &Path, id: &str) -> Result<Self> {
        let compiler = compiler()?;
        let dir = target.join("core/v1/native");
        storage::directory(&dir, true).map_err(|_| Blocked("NATIVE_CHANNEL_DIRECTORY"))?;
        let lease = storage::lock(&target.join("core/v1/native.lock")).map_err(io_err)?;
        // Reserve a private session slot under the lease. A forced shutdown
        // may strand a wrapper. Neither PID reuse nor a later ordinary CLI
        // check may cause us to open, replace or remove a stranded image.
        let slot = if env::args_os().nth(1).as_deref() == Some("__session_check".as_ref()) {
            let mut index = 0;
            loop {
                let candidate = dir.join(format!("{id}-s{index}"));
                match fs::create_dir(&candidate) {
                    Ok(()) => break candidate,
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists && index < 1023 => {
                        index += 1
                    }
                    Err(_) => return Err(Blocked("NATIVE_CHANNEL_DIRECTORY")),
                }
            }
        } else {
            let candidate = dir.join(id);
            fs::create_dir(&candidate).map_err(|_| Blocked("NATIVE_CHANNEL_DIRECTORY"))?;
            candidate
        };
        let handle = File::options()
            .read(true)
            .custom_flags(DIR_FLAGS)
            .share_mode(3)
            .open(&slot)
            .map_err(io_err)?;
        if storage::redirected(&handle.metadata().map_err(io_err)?) {
            return Err(Blocked("NATIVE_CHANNEL_DIRECTORY"));
        }
        let path = slot.join(NAME);
        let mut owned = Self {
            path,
            compiler,
            image: None,
            slot: Some(handle),
            _lease: lease,
        };
        let source = fs::read(env::current_exe().map_err(io_err)?).map_err(io_err)?;
        let mut dst = File::options()
            .write(true)
            .create_new(true)
            .share_mode(0)
            .open(&owned.path)
            .map_err(io_err)?;
        io::Write::write_all(&mut dst, &source).map_err(io_err)?;
        // This image is consumed only in this boot, under this lease.
        // Closing the writer and comparing every byte through the pinned
        // read handle below is mandatory. Forcing the image to stable
        // storage is not: no restart ever adopts an interrupted slot.
        // Durable state and evidence use their own, unchanged sync path.
        if !crate::reuse::enabled("native") {
            dst.sync_all().map_err(io_err)?;
        }
        drop(dst);
        let mut image = File::options()
            .read(true)
            .share_mode(1)
            .custom_flags(0x0020_0000)
            .open(&owned.path)
            .map_err(io_err)?;
        let mut actual = Vec::new();
        if storage::redirected(&image.metadata().map_err(io_err)?)
            || io::Read::read_to_end(&mut image, &mut actual).is_err()
            || actual != source
        {
            return Err(Blocked("NATIVE_CHANNEL_MISMATCH"));
        }
        owned.image = Some(image);
        Ok(owned)
    }
    pub fn configure(&self, cmd: &mut Command) {
        cmd.env("RUSTC", &self.compiler)
            .env(DRIVER, &self.compiler)
            .env("RUSTC_WORKSPACE_WRAPPER", &self.path);
    }
}
impl Drop for Channel {
    fn drop(&mut self) {
        if let Some(image) = self.image.take() {
            drop(image);
            if storage::regular(&self.path).is_ok_and(|v| v) {
                let _ = fs::remove_file(&self.path);
            }
        }
        // Release the directory handle before removing this empty slot.
        // No recursive deletion, even if another process introduced entries.
        drop(self.slot.take());
        if let Some(slot) = self.path.parent() {
            let _ = fs::remove_dir(slot);
        }
    }
}
