//! Proof-neutral M2 reuse. The actor keeps only a per-open-workspace
//! observation. It is never persisted, or provided by the RPC client.
mod identity;

use crate::{build, options::Options, project::Project, store::Store, Error, Result};
use core_engine::digest;
use serde_json::{json, Value};
use std::{env, fs, path::Path, time::Instant};

pub(crate) fn enabled(key: &str) -> bool {
    match env::var_os("CORE_S_REUSE") {
        None => true,
        Some(v) => v == "all" || v == key,
    }
}

pub(crate) fn measuring() -> bool {
    env::var_os("CORE_S_MEASURE").as_deref() == Some("1".as_ref())
}

#[derive(Default)]
pub(crate) struct Run {
    pub prior: Value,
    pub next: Value,
    began: Option<Instant>,
    metadata: u32,
    metadata_ns: u64,
    tools: u32,
    tools_ns: u64,
    cli: u32,
    cli_ns: u64,
    revalidate: u64,
    check: u32,
    check_ns: u64,
    discovery: &'static str,
    tool_status: &'static str,
    image_status: &'static str,
    guard: Option<String>,
    exe: Option<String>,
}

fn elapsed(t: Instant) -> u64 {
    t.elapsed().as_nanos() as u64
}

fn tool_key(o: &Options, p: &Project, memo: &mut Value) -> Option<String> {
    let identity = identity::tools()?.bind(memo)?;
    let home = cargo_home(&p.root)?;
    // Cargo just resolved this graph under the writer lock. Bind the probe
    // to selection, all effective settings, feature resolution and manifests.
    let mut manifests = Vec::new();
    for path in p
        .pinned
        .iter()
        .filter(|p| p.ends_with("Cargo.toml"))
        .cloned()
        .chain([p.root.join("Cargo.toml"), p.root.join("Cargo.lock")])
    {
        manifests.push((
            digest(path.as_os_str().as_encoded_bytes()),
            digest(fs::read(path).ok()?),
        ));
    }
    for base in p.root.ancestors().map(|p| p.join(".cargo")).chain([home]) {
        for key in ["config", "config.toml"] {
            let path = base.join(key);
            if path.try_exists().ok()? {
                // Cargo supports includes, environment overrides, compiler
                // selection and target changes. Unknown config falls back.
                let bytes = fs::read(path).ok()?;
                let cfg = std::str::from_utf8(&bytes)
                    .ok()?
                    .parse::<toml::Value>()
                    .ok()?;
                if !cfg
                    .as_table()?
                    .keys()
                    .all(|k| matches!(k.as_str(), "source" | "net"))
                {
                    return None;
                }
                manifests.push((key.into(), digest(bytes)));
            }
        }
    }
    for base in p.root.ancestors() {
        for name in ["rust-toolchain", "rust-toolchain.toml"] {
            let path = base.join(name);
            if path.try_exists().ok()? {
                return None;
            }
        }
    }
    Some(digest(
        serde_json::to_vec(&(identity, o.selection(), &p.graph, &p.features, manifests)).ok()?,
    ))
}

pub(crate) fn cargo_home(root: &Path) -> Option<std::path::PathBuf> {
    match env::var_os("CARGO_HOME").filter(|x| !x.is_empty()) {
        Some(home) => Some(root.join(home)),
        None => env::home_dir().map(|home| home.join(".cargo")),
    }
}

pub(crate) fn file_stamp(path: &Path) -> Option<String> {
    identity::file(path)
}

pub(crate) fn image_stamp() -> Option<String> {
    identity::file(&env::current_exe().ok()?)
}

// Publication is stricter than admission to the memo. Also fence paths
// which cannot be memoized, including proxies selected through PATH.
pub(crate) fn tool_stamp(root: &Path) -> Option<String> {
    let mut stamps = Vec::new();
    for (key, name) in [("CARGO", "cargo"), ("RUSTC", "rustc")] {
        let mut tool = std::path::PathBuf::from(env::var_os(key).unwrap_or_else(|| name.into()));
        if cfg!(windows) && tool.extension().is_none() {
            tool.set_extension("exe");
        }
        let selected = if tool.components().count() > 1 {
            root.join(tool)
        } else {
            env::split_paths(&env::var_os("PATH")?)
                .map(|dir| root.join(dir).join(&tool))
                .find(|p| {
                    #[cfg(unix)]
                    {
                        use std::os::unix::fs::PermissionsExt;
                        p.metadata()
                            .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
                    }
                    #[cfg(not(unix))]
                    p.is_file()
                })?
        };
        let actual = selected.canonicalize().ok()?;
        stamps.push((
            digest(selected.as_os_str().as_encoded_bytes()),
            identity::file(&actual)?,
        ));
    }
    Some(digest(
        serde_json::to_vec(&(stamps, identity::tools().map(|set| set.stamp))).ok()?,
    ))
}

impl Run {
    pub fn start(&mut self) {
        self.began = Some(Instant::now());
        self.next = Value::Null;
    }

    pub fn metadata(&mut self, o: &Options) -> Result<Project> {
        self.metadata += 1;
        let now = Instant::now();
        let value = build::metadata(o);
        self.metadata_ns += elapsed(now);
        value
    }

    // Only reuse the location of an existing lease, never the graph. No
    // file is created and no state can be read or committed speculatively.
    // Authoritative metadata is still obtained both under the lock and
    // after compilation. On mismatch drop the hint and rediscover normally.
    pub fn project(&mut self, o: &Options, serving: bool) -> Result<(Project, Option<Store>)> {
        let optimize = o.command == "check"
            && !o.cold
            && !o.agent_v3
            && o.manifest.is_none()
            && o.preview_target.is_none()
            && enabled("metadata");
        self.discovery = if optimize { "miss" } else { "off" };
        if serving {
            crate::serve::barrier("beforelock", None);
        }
        if optimize {
            let now = Instant::now();
            let initial = env::current_dir().ok().and_then(|cwd| {
                let root_key = digest(cwd.as_os_str().as_encoded_bytes());
                if serving && self.prior["root"] != root_key {
                    return None;
                }
                let target = cwd.join("target");
                if !crate::serve::inputs::root_ok(&cwd)
                    || !serving
                        && env::var_os("CARGO_TARGET_DIR").is_some_and(|v| Path::new(&v) != target)
                {
                    return None;
                }
                Some((Store::existing(&target, &cwd)?, cwd, target))
            });
            self.revalidate += elapsed(now);
            if let Some((lease, root, target)) = initial {
                if serving {
                    crate::serve::barrier("locked", None);
                }
                let p = self.metadata(o)?;
                if root == p.root && target == p.target {
                    self.discovery = "lease";
                    return Ok((p, Some(lease)));
                }
                self.discovery = "location_changed";
            }
        }
        let p = self.metadata(o)?;
        if serving {
            let cwd = env::current_dir().map_err(|_| Error::Fault("CWD"))?;
            if !crate::paths::same_dir(&p.root, &cwd)
                || p.target != p.root.join("target")
                || !crate::serve::inputs::root_ok(&p.root)
            {
                return Err(Error::Blocked("STALE"));
            }
        }
        let store = if o.cold || o.agent_v3 {
            None
        } else {
            Some(Store::open(&p.target, &p.root)?)
        };
        if serving {
            crate::serve::barrier("locked", None);
        }
        let next = self.metadata(o)?;
        if p.target != next.target || p.root != next.root {
            return Err(Error::Blocked("STALE"));
        }
        Ok((next, store))
    }

    pub fn bind(&mut self, o: &Options, p: &Project, serving: bool) {
        self.next["root"] = json!(digest(p.root.as_os_str().as_encoded_bytes()));
        let start = Instant::now();
        self.exe = image_stamp();
        self.guard = if serving && enabled("tools") && o.bare().is_none() && o.tools().is_none() {
            self.next["toolset"] = self.prior["toolset"].clone();
            tool_key(o, p, &mut self.next["toolset"])
        } else {
            None
        };
        self.revalidate += elapsed(start);
        self.tool_status = if !serving || !enabled("tools") {
            "off"
        } else if self.guard.is_none() {
            "unbound"
        } else if self.prior["tools"].is_null() {
            "cold"
        } else {
            "key_changed"
        };
    }

    pub fn validate(&mut self, o: &Options, p: &Project) -> Result<()> {
        let start = Instant::now();
        let ok = self.exe == image_stamp()
            && (self.guard.is_none() || self.guard == tool_key(o, p, &mut self.next["toolset"]));
        self.revalidate += elapsed(start);
        if ok {
            Ok(())
        } else {
            Err(Error::Blocked("STALE"))
        }
    }

    pub fn probes(&mut self, run: impl FnOnce() -> Result<Value>) -> Result<Value> {
        let value = if self.guard.as_ref().is_some_and(|k| self.prior["key"] == *k)
            && self.prior["tools"].is_object()
        {
            self.tool_status = "hit";
            self.prior["tools"].clone()
        } else {
            let now = Instant::now();
            let value = run()?;
            self.tools += 3;
            self.tools_ns += elapsed(now);
            value
        };
        if let Some(key) = &self.guard {
            self.next["key"] = json!(key);
            self.next["tools"] = value.clone();
        }
        Ok(value)
    }

    pub fn image(&mut self, read: impl FnOnce() -> Result<String>) -> Result<String> {
        let start = Instant::now();
        let cached = self
            .exe
            .as_ref()
            .filter(|id| enabled("cli") && self.prior["image"] == **id)
            .and_then(|_| self.prior["digest"].as_str());
        let hash = if let Some(hash) = cached {
            self.image_status = "hit";
            hash.to_owned()
        } else {
            self.image_status = if !enabled("cli") {
                "off"
            } else if self.exe.is_none() {
                "unbound"
            } else {
                "cold"
            };
            self.cli += 1;
            read()?
        };
        self.next["image"] = json!(self.exe);
        self.next["digest"] = json!(hash);
        self.cli_ns += elapsed(start);
        Ok(hash)
    }

    pub fn compile<T>(&mut self, run: impl FnOnce() -> T) -> T {
        let start = Instant::now();
        self.check += 1;
        let v = run();
        self.check_ns += elapsed(start);
        v
    }

    pub fn summary(&self, job: &crate::Session) -> Value {
        json!({"cache":job.analysis.stats,"extra_checks":job.preview.checks,"pool_builds":job.preview.builds,
            "calls":{"metadata":self.metadata,"tools":self.tools,"cli":self.cli,"check":self.check},
            "ns":{"metadata":self.metadata_ns,"tools":self.tools_ns,"cli":self.cli_ns,"revalidate":self.revalidate,
                "cargo_check":self.check_ns,"worker_total":self.began.map(elapsed).unwrap_or(0),"process":0},
            "reuse":{"metadata":self.discovery,"tools":self.tool_status,"cli":self.image_status}})
    }
}
