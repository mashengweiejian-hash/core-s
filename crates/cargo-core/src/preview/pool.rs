//! Optional dependency-only input for a preview, never a proof or user target.
//! SDK + parser; v3 can add a pinned, owner-approved registry closure.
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

// Only local SDKs with a reviewed manifest can populate the dependency pool.
fn pool_version(sdk: &Path) -> Option<&'static str> {
    match digest(fs::read(sdk.join("Cargo.toml")).ok()?).as_str() {
        "9c5e61b87f540305469682e812a34729fda6c3713d5d416b98613fd8a608cbe6" => Some("1.0.0"),
        "b6de982c33a106e34676ddbd63ff1cae505db6baa2ff3250dda83f278f08eeb7" => Some("0.8.0"),
        "df1dee35c43504a7f61784bf3fe7b49178f569f3f05c7315ed392b1a301aa652" => Some("0.7.0"),
        "ae6b9117039ab0adaa758a5050e5ccf3be0f3ba4be674f09c99f9a9eacf5281e" => Some("0.6.0"),
        "ddaf230ddf7be20ad05395f0a8b62b86a50fa9cd9011c6c3ff14511322d66d31" => Some("0.5.0"),
        "01e49847f1a39616d14774d5d3fe305663b68ff0be99fb73d033f3e14dfe19cf" => Some("0.4.0"),
        "117399dcd117ffeb9bc577200918ce68d879083c77a38494222239524fbc7379" => Some("0.3.0"),
        _ => None,
    }
}

fn key(p: &Project, s: &Snapshot, o: &Options) -> Option<(String, PathBuf)> {
    // Only ordinary native dev/check units for the first slice. Non-standard
    // build layouts and overrides remain fully checked in a clean directory.
    require(
        !o.release
            && o.target.is_none()
            && p.materials.len() == 6 + p.policy.as_ref().map_or(0, |v| v.external.len()),
    )?;
    let mut sdk = None;
    for (id, dir) in &p.materials {
        if p.policy.as_ref().is_some_and(|v| v.external.contains(id)) {
            continue;
        }
        storage::directory(dir, false).ok()?;
        let name = dir.file_name()?.to_str()?;
        if matches!(name, "core-contracts" | "core-spec") {
            require(!crate::paths::inside(dir, &p.root))?;
            if name == "core-contracts" {
                pool_version(dir)?;
                sdk = Some(dir.clone());
            }
        } else {
            let expected = CHAIN.iter().find(|(k, _)| *k == name)?.1;
            let mut items = BTreeMap::new();
            source(dir, dir, &mut items)?;
            if o.agent_v3 {
                items.remove(".cargo-checksum.json");
            }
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
    if s.binding["config"] != digest("[]") {
        require(o.agent_v3)?;
        let dir = PathBuf::from(env::var_os("CARGO_HOME")?);
        let raw = fs::read_to_string(dir.join("config.toml")).ok()?;
        let prefix = "[source.crates-io]\nreplace-with = \"sealed\"\n[source.sealed]\ndirectory = ";
        let path: String = serde_json::from_str(
            raw.strip_prefix(prefix)?
                .strip_suffix("\n[net]\noffline = true\n")?,
        )
        .ok()?;
        require(
            Path::new(&path).is_absolute()
                && !path.contains(['\n', '\r'])
                && s.binding["config"] == digest(json!([digest(raw)]).to_string()),
        )?;
    }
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
    let token = digest(
        json!([
            if o.agent_v3 {
                "mixed-check-build-v2"
            } else {
                "sdk-check-v1"
            },
            s.binding,
            p.materials,
            envs
        ])
        .to_string(),
    );
    Some((format!("{id}{token}"), sdk?))
}

// Never treat business or arbitrary build dependencies as reusable.
const DERIVE: [&str; 2] = ["serde_derive@1.0.230", "syn@3.0.10"];
const SERIALIZATION: [&str; 6] = [
    "serde@1.0.230",
    "serde_core@1.0.230",
    "serde_json@1.0.154",
    "itoa@1.0.19",
    "memchr@2.8.4",
    "zmij@1.0.23",
];
const FULL: usize = 6 + DERIVE.len() + SERIALIZATION.len();

// Policy checks the tree, effective features and execution approvals before
// this step. Require exact registry IDs in addition to those policy checks.
fn materials(p: &Project) -> BTreeSet<String> {
    let mut set = BTreeSet::new();
    for id in p.materials.keys() {
        if !p.policy.as_ref().is_some_and(|v| v.external.contains(id)) {
            set.insert(id.clone());
        }
    }
    for group in [&DERIVE[..], &SERIALIZATION[..]] {
        let ids: Vec<_> = group
            .iter()
            .map(|name| format!("registry+https://github.com/rust-lang/crates.io-index#{name}"))
            .collect();
        if !ids.iter().all(|id| {
            p.policy.as_ref().is_some_and(|v| v.external.contains(id))
                && p.materials.contains_key(id)
        }) {
            break;
        }
        set.extend(ids);
    }
    set
}

fn make(
    o: &Options,
    dir: &Path,
    sdk: &Path,
    packages: &BTreeSet<String>,
    stage: &mut &'static str,
) -> Option<Vec<u8>> {
    let derive = match packages.len() {
        FULL => "serde={version=\"=1.0.230\",features=[\"derive\"]}\nserde_json=\"=1.0.154\"",
        8 => "serde_derive=\"=1.0.230\"",
        6 => "",
        _ => return None,
    };
    let input = dir.join(".core-producer");
    fs::create_dir(&input).ok()?;
    fs::create_dir(input.join("src")).ok()?;
    File::create_new(input.join("src/lib.rs")).ok()?;
    let version = pool_version(sdk)?;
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
core-contracts={{path="{path}",version="={version}"}}
{derive}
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
    *stage = "prepare";
    cargo(&["generate-lockfile", "--offline"])?;
    if o.agent_v3 {
        *stage = "graph";
        let graph: Value =
            serde_json::from_slice(&cargo(&["metadata", "--format-version=1", "--frozen"])?)
                .ok()?;
        let root = graph["resolve"]["root"].as_str()?;
        let resolved: BTreeSet<_> = graph["packages"]
            .as_array()?
            .iter()
            .filter_map(|v| v["id"].as_str())
            .filter(|v| *v != root)
            .map(String::from)
            .collect();
        require(resolved == *packages)?;
    }
    *stage = "check";
    let mut stdout = cargo(&["check", "--lib", "--frozen", "--message-format=json"])?;
    if packages.len() == FULL {
        // A linked, dependency-only producer supplies rlibs for test --no-run.
        // No user code, dev adapter or proof is ever a producer input.
        *stage = "build";
        stdout.extend(cargo(&[
            "build",
            "--lib",
            "--frozen",
            "--message-format=json",
        ])?);
    }
    *stage = "pack";
    image::pack(&target, &stdout, packages, stage)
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
        // Fixed diagnostic vocabulary only. No paths, keys or error text.
        let mut stage = if o.cache_off { "off" } else { "key" };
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
            stage = "home";
            let home = env::home_dir()?;
            stage = "pool";
            let pool = store::Pool::open(&home, &p.root, &p.target)?;
            stage = "obtain";
            let (raw, hit) = pool.obtain(&k, || {
                stage = "producer";
                let pack = make(o, dir, &sdk, &materials(p), &mut stage)?;
                stage = "rebind";
                require(key(p, &p.snapshot(self.tools).ok()?, o)?.0 == k)?;
                stage = "store";
                Some(pack)
            })?;
            stage = "deadline";
            require(Instant::now() < self.deadline)?;
            let begin = Instant::now();
            bytes = raw.len();
            stage = "unpack";
            image::unpack(&raw, o.preview_target.as_deref()?, materials(p).len())?;
            copy = begin.elapsed().as_micros();
            stage = if hit { "ready" } else { "built" };
            status = if hit { "hit" } else { "built" };
            Some(())
        };
        let ok = work().is_some();
        self.meter
            .rows
            .push(json!({"source":status,"image_bytes":bytes,
            "prepare_us":start.elapsed().as_micros()-copy,"copy_us":copy}));
        if o.agent_v3 && o.preview_stats {
            if let Some(row) = self.meter.rows.last_mut() {
                row["stage"] = json!(stage);
            }
        }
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
