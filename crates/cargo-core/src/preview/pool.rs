//! Optional dependency-only input for a preview, never a proof or user target.
//! Only the audited local SDK pair and its exact parser chain are eligible.
mod image;
#[cfg(unix)]
#[path = "pool/unix.rs"]
mod os;
#[cfg(windows)]
#[path = "pool/windows.rs"]
mod os;
mod store;
use super::*;
use core_engine::digest;
use core_verify::storage;
use std::{
    collections::BTreeMap,
    env,
    fs::{self, File},
    path::{Path, PathBuf},
    process::Command,
};

fn require(ok: bool) -> Option<()> {
    ok.then_some(())
}

// Sorted relative UTF-8 names plus SHA-256 of each unpacked file, excluding
// Cargo's own extraction marker. Different sources must take the cold path.
pub(crate) const CHAIN: [(&str, &str); 4] = [
    (
        "syn-2.0.104",
        "8c610f878733dbae8eee7fffe044fdcd1b2143a0f83a44e97986ffb0d3b08a9d",
    ),
    (
        "proc-macro2-1.0.107",
        "707aec134ed301114ef4df6b23ef19d6ceba0c08be3c25cf477fd0bfa1559f3d",
    ),
    (
        "quote-1.0.47",
        "ec03dd4852fb1c27b89e194dca81f9a19525b2e37b6206ccddbb3ace5678920b",
    ),
    (
        "unicode-ident-1.0.27",
        "4fbcc12457b02869cea2c8ed5c3db9e90c32cfd24c7b723237427b089910bf15",
    ),
];

pub(crate) fn source(base: &Path, dir: &Path, items: &mut BTreeMap<String, String>) -> Option<()> {
    for entry in fs::read_dir(dir).ok()? {
        let p = entry.ok()?.path();
        let m = fs::symlink_metadata(&p).ok()?;
        require(!storage::redirected(&m))?;
        let rel = p.strip_prefix(base).ok()?;
        require(rel.components().count() < 14 && items.len() < 512)?;
        if m.is_dir() {
            source(base, &p, items)?
        } else if rel != Path::new(".cargo-ok") {
            require(m.is_file() && m.len() < 8 << 20)?;
            items.insert(rel.to_str()?.replace('\\', "/"), digest(fs::read(p).ok()?));
        }
    }
    Some(())
}

fn key(p: &Project, s: &Snapshot, o: &Options) -> Option<(String, PathBuf)> {
    // Only ordinary native dev/check units for the first slice. Non-standard
    // build layouts and overrides remain fully checked in a clean directory.
    require(!o.release && o.target.is_none() && p.materials.len() == 6)?;
    let mut sdk = None;
    for dir in p.materials.values() {
        storage::directory(dir, false).ok()?;
        let name = dir.file_name()?.to_str()?;
        if matches!(name, "core-contracts" | "core-spec") {
            require(!dir.starts_with(&p.root))?;
            if name == "core-contracts" {
                require(
                    digest(fs::read(dir.join("Cargo.toml")).ok()?)
                        == "117399dcd117ffeb9bc577200918ce68d879083c77a38494222239524fbc7379",
                )?;
                sdk = Some(dir.clone());
            }
        } else {
            let expected = CHAIN.iter().find(|(k, _)| *k == name)?.1;
            let mut items = BTreeMap::new();
            source(dir, dir, &mut items)?;
            let manifest: String = items.iter().map(|(k, v)| format!("{k}:{v}\n")).collect();
            require(digest(manifest) == expected)?;
        }
    }
    let mut envs = BTreeMap::new();
    for (k, v) in env::vars_os() {
        let k = k.to_str()?;
        let upper = k.to_ascii_uppercase();
        if upper.starts_with("CARGO_BUILD_") && upper != "CARGO_BUILD_JOBS"
            || upper.starts_with("CARGO_PROFILE_")
            || matches!(
                upper.as_str(),
                "RUSTFLAGS"
                    | "CARGO_ENCODED_RUSTFLAGS"
                    | "CARGO_TARGET_DIR_OVERRIDE"
                    | "RUSTC_BOOTSTRAP"
                    | "CARGO_MAKEFLAGS"
            ) && !v.is_empty()
        {
            return None;
        }
        // Never serialize environment values in a receipt or diagnostic.
        if !matches!(
            upper.as_str(),
            "_" | "SHLVL" | "OLDPWD" | "CARGO_TARGET_DIR"
        ) {
            envs.insert(k.to_owned(), digest(v.as_encoded_bytes()));
        }
    }
    require(s.binding["config"] == digest("[]"))?;
    // The observer, Cargo and compiler can be replaced under the same path.
    for (name, program) in [("CARGO", "cargo"), ("RUSTC", "rustc")] {
        let path = if let Some(path) = env::var_os(name) {
            PathBuf::from(path)
        } else {
            let exe = format!("{program}{}", env::consts::EXE_SUFFIX);
            env::split_paths(&env::var_os("PATH")?)
                .map(|x| x.join(&exe))
                .find(|p| p.is_file())?
        };
        require(path.is_absolute())?;
        envs.insert(format!(":bin:{name}"), digest(fs::read(path).ok()?));
    }
    let id = digest(p.root.as_os_str().as_encoded_bytes());
    let token = digest(json!(["sdk-check-v1", s.binding, p.materials, envs]).to_string());
    Some((format!("{id}{token}"), sdk?))
}

fn make(o: &Options, dir: &Path, sdk: &Path, packages: &BTreeSet<String>) -> Option<Vec<u8>> {
    let input = dir.join(".core-producer");
    fs::create_dir(&input).ok()?;
    fs::create_dir(input.join("src")).ok()?;
    File::create_new(input.join("src/lib.rs")).ok()?;
    let path = sdk.to_str()?.replace('\\', "/");
    require(!path.contains(['"', '\n', '\r']))?;
    fs::write(
        input.join("Cargo.toml"),
        format!(
            r#"[package]
name="core_pool_probe"
version="0.0.0"
edition="2021"
[workspace]
[dependencies]
core-contracts={{path="{path}",version="=0.3.0"}}
"#
        ),
    )
    .ok()?;
    let target = input.join("target");
    let mut config = o.clone();
    config.preview_target = Some(target.clone());
    let cargo = |args: &[&str]| {
        let mut cmd = Command::new(env::var_os("CARGO").unwrap_or_else(|| "cargo".into()));
        cmd.current_dir(&input).args(args);
        let out = crate::timed::output(cmd, &config).ok()?;
        out.status.success().then_some(out.stdout)
    };
    cargo(&["generate-lockfile", "--offline"])?;
    let stdout = cargo(&["check", "--lib", "--frozen", "--message-format=json"])?;
    image::pack(&target, &stdout, packages)
}

#[derive(Default)]
pub(super) struct Meter {
    pub rows: Vec<Value>,
}

impl Preview<'_> {
    pub(super) fn populate(&mut self, dir: &Path, o: &Options) -> Option<()> {
        let start = Instant::now();
        let mut status = if o.cache_off {
            "disabled"
        } else {
            "unsupported"
        };
        let mut bytes = 0;
        let mut copy = 0;
        let p = self.original;
        let snap = self.snapshot;
        let mut work = || {
            if o.cache_off {
                return None;
            }
            let (k, sdk) = key(p, snap, o)?;
            status = "unavailable";
            let home = env::home_dir()?;
            let pool = store::Pool::open(&home, &p.root, &p.target)?;
            let (raw, hit) = pool.obtain(&k, || {
                let pack = make(o, dir, &sdk, &p.materials.keys().cloned().collect())?;
                require(key(p, &p.snapshot(self.tools).ok()?, o)?.0 == k)?;
                Some(pack)
            })?;
            require(Instant::now() < self.deadline)?;
            let begin = Instant::now();
            bytes = raw.len();
            image::unpack(&raw, o.preview_target.as_deref()?)?;
            copy = begin.elapsed().as_micros();
            status = if hit { "hit" } else { "built" };
            Some(())
        };
        let ok = work().is_some();
        self.meter
            .rows
            .push(json!({"source":status,"image_bytes":bytes,
            "prepare_us":start.elapsed().as_micros()-copy,"copy_us":copy}));
        // A failed extraction never contributes a partial target to Cargo.
        require(ok || !o.preview_target.as_ref()?.try_exists().ok()?)
    }
}

// The policy loader may only read an existing owner-only, sealed record.
pub(crate) fn sealed_policy(dir: &Path) -> Option<Vec<u8>> {
    require(dir.is_dir() && core_engine::source_path(dir))?;
    os::directory(dir)?;
    store::read(&dir.join("approvals.json"), 1 << 20).map(|x| x.0)
}
