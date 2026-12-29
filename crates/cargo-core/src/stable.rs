//! A project declaration can confirm the installed stable toolchain, never select a tool.
//! Resolve direct binaries without invoking a rustup proxy in the workspace.
use crate::{bare::Pins, options::Options, Error::Blocked, Result};
use core_engine::{digest, source_path, Rules};
use serde_json::json;
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

#[derive(Clone, PartialEq)]
pub struct Verified {
    pub compiler: PathBuf,
    pub cargo: PathBuf,
    pub pins: Pins,
    pub identity: String,
    // The two diff exports have different physical roots.
    pub local: String,
}

fn bad() -> crate::Error {
    Blocked("TOOLCHAIN_OVERRIDE")
}

fn declared(raw: &str, version: &str, targets: &str) -> bool {
    let Ok(t) = toml::from_str::<toml::value::Table>(raw) else {
        return false;
    };
    let Some(channel) = t.get("toolchain").and_then(toml::Value::as_table) else {
        return false;
    };
    t.len() == 1
        && channel
            .keys()
            .all(|k| matches!(k.as_str(), "channel" | "profile" | "targets"))
        && channel
            .get("profile")
            .is_none_or(|v| matches!(v.as_str(), Some("minimal" | "default")))
        && channel.get("targets").is_none_or(|v| {
            v.as_array().is_some_and(|list| {
                !list.is_empty()
                    && list.iter().all(|v| {
                        v.as_str().is_some_and(|s| {
                            !s.is_empty()
                                && s.split('-').count() >= 3
                                && targets.lines().any(|t| t == s)
                        })
                    })
            })
        })
        && channel
            .get("channel")
            .and_then(toml::Value::as_str)
            .is_some_and(|v| v == "stable" || v == version)
}

fn pin(path: &Path, pins: &mut Pins) -> Result<Vec<u8>> {
    if !source_path(path) || !path.is_file() {
        return Err(bad());
    }
    let bytes = fs::read(path).map_err(|_| bad())?;
    pins.insert(path.to_owned(), digest(&bytes));
    Ok(bytes)
}

impl Verified {
    fn read() -> Result<Self> {
        let cwd = env::current_dir().map_err(|_| bad())?;
        let home = env::var_os("RUSTUP_HOME")
            .map(PathBuf::from)
            .or_else(|| env::home_dir().map(|d| d.join(".rustup")))
            .ok_or_else(bad)?;
        if !home.is_absolute() {
            return Err(bad());
        }
        let os = if cfg!(windows) {
            "pc-windows-msvc"
        } else if cfg!(target_os = "macos") {
            "apple-darwin"
        } else if cfg!(target_os = "linux") {
            "unknown-linux-gnu"
        } else {
            return Err(bad());
        };
        let host = format!("{}-{os}", env::consts::ARCH);
        let channel = format!("stable-{host}");
        let base = home
            .canonicalize()
            .map_err(|_| bad())?
            .join("toolchains")
            .join(&channel);
        if base.starts_with(&cwd) || !source_path(&base) {
            return Err(bad());
        }
        let tool = |name: &str| {
            base.join("bin")
                .join(format!("{name}{}", env::consts::EXE_SUFFIX))
        };
        let compiler = tool("rustc");
        let cargo = tool("cargo");
        if env::var_os("RUSTUP_TOOLCHAIN").is_some_and(|v| v != "stable" && v != channel.as_str())
            || env::var_os("CARGO")
                .is_some_and(|v| Path::new(&v).canonicalize().ok() != cargo.canonicalize().ok())
        {
            return Err(bad());
        }
        let mut pins = Pins::new();
        pin(&compiler, &mut pins)?;
        pin(&cargo, &mut pins)?;
        let out = Command::new(&compiler)
            .current_dir(&base)
            .arg("-vV")
            .output()
            .map_err(|_| bad())?;
        if !out.status.success() {
            return Err(bad());
        }
        let version = String::from_utf8(out.stdout).map_err(|_| bad())?;
        let release = version
            .lines()
            .find_map(|l| l.strip_prefix("release: "))
            .ok_or_else(bad)?;
        if !version.lines().any(|l| l == format!("host: {host}"))
            || release.split('.').count() != 3
            || !release
                .split('.')
                .all(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
        {
            return Err(bad());
        }
        let tools = digest(json!([version, pins]).to_string());
        // Query the installed compiler only. A declaration cannot select a
        // target for the actual proof or cause an install through a proxy.
        let mut target_list = None;
        let mut declarations = Vec::new();
        let mut chain = Vec::new();
        for dir in cwd.ancestors() {
            for name in ["rust-toolchain", "rust-toolchain.toml"] {
                let path = dir.join(name);
                match path.symlink_metadata() {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => chain.push((path, None)),
                    Ok(_) if name.ends_with(".toml") => {
                        let data = pin(&path, &mut pins)?;
                        if target_list.is_none() {
                            let out = Command::new(&compiler)
                                .current_dir(&base)
                                .args(["--print", "target-list"])
                                .output()
                                .map_err(|_| bad())?;
                            if !out.status.success() {
                                return Err(bad());
                            }
                            target_list = Some(String::from_utf8(out.stdout).map_err(|_| bad())?);
                        }
                        if !declared(
                            std::str::from_utf8(&data).map_err(|_| bad())?,
                            release,
                            target_list.as_deref().ok_or_else(bad)?,
                        ) {
                            return Err(bad());
                        }
                        declarations.push((chain.len(), digest(&data)));
                        let stamp = crate::reuse::file_stamp(&path).ok_or_else(bad)?;
                        chain.push((path, Some(stamp)));
                    }
                    _ => return Err(bad()),
                }
            }
        }
        let identity = digest(json!([tools, declarations]).to_string());
        let local = digest(json!([chain, pins]).to_string());
        Ok(Self {
            compiler,
            cargo,
            identity,
            local,
            pins,
        })
    }
}

impl Options {
    pub fn tools(&self) -> Option<&Verified> {
        self.stable.get()
    }
    pub fn verify_tools(&self) -> Result<()> {
        if self.rules != Rules::V10 {
            return Ok(());
        }
        let now = Verified::read()?;
        if let Some(old) = self.tools() {
            if old != &now {
                return Err(Blocked("STALE"));
            }
        } else {
            self.stable.set(now).map_err(|_| bad())?;
        }
        Ok(())
    }
}

// Bind rustup's target-specific inventory as well as the actual bytes. Two
// AArch64 targets share an architecture name but not an ABI or an inventory.
pub fn component(t: &str, root: &str, cfg: &str, pins: &mut Pins) -> Result<&'static str> {
    let abi = if t == "aarch64-unknown-none-softfloat" {
        "softfloat"
    } else {
        ""
    };
    let facts: Vec<_> = cfg
        .lines()
        .filter(|l| l.starts_with("target_abi="))
        .collect();
    if facts.len() != 1 || facts[0] != format!("target_abi=\"{abi}\"") {
        return Err(Blocked("TARGET_ABI"));
    }
    let base = Path::new(root.trim());
    let manifest = base
        .join("lib/rustlib")
        .join(format!("manifest-rust-std-{t}"));
    if !source_path(&manifest) || !manifest.is_file() || pins.is_empty() {
        return Err(Blocked("TARGET_INVENTORY"));
    }
    let raw = fs::read_to_string(&manifest).map_err(|_| bad())?;
    let expected = base.join("lib/rustlib").join(t).join("lib");
    if !pins.keys().all(|path| {
        if path.parent() != Some(expected.as_path()) {
            return false;
        }
        let Some(s) = path.strip_prefix(base).ok().and_then(Path::to_str) else {
            return false;
        };
        let entry = format!("file:{}", s.replace('\\', "/"));
        raw.lines().any(|l| l.replace('\\', "/") == entry)
    }) {
        return Err(Blocked("TARGET_INVENTORY"));
    }
    pins.insert(manifest, digest(raw));
    Ok(abi)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn optional_install_hints_are_data_only() {
        let accepted = |fields: &str| {
            declared(
                &format!("[toolchain]\nchannel='stable'\n{fields}"),
                "1.90.0",
                "aarch64-unknown-none\nx86_64-unknown-none",
            )
        };
        for profile in ["default", "minimal"] {
            assert!(accepted(&format!(
                "profile='{profile}'\ntargets=['aarch64-unknown-none','x86_64-unknown-none']"
            )));
        }
        for bad in [
            "components=[]",
            "profile='complete'",
            "profile=1",
            "targets=[]",
            "targets='bad'",
            "targets=[1]",
            "targets=['not-a-target']",
            "targets=['../path']",
            "targets=['']",
            "path='x'",
            "[extra]",
        ] {
            assert!(!accepted(bad), "{bad}");
        }
    }
    #[test]
    fn exact_channel_only() {
        for c in ["stable", "1.90.0", "nightly", "1.90", "1.90.1"] {
            assert_eq!(
                declared(&format!("[toolchain]\nchannel='{c}'"), "1.90.0", ""),
                matches!(c, "stable" | "1.90.0")
            );
        }
        for suffix in [
            "path='elsewhere'",
            "unknown=1",
            "[extra]",
            "channel='stable'",
            "[",
        ] {
            assert!(!declared(
                &format!("[toolchain]\nchannel='stable'\n{suffix}"),
                "1.90.0",
                ""
            ));
        }
    }
}
