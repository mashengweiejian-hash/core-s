//! Environment and source inputs have separate digests. Only source changes
//! are eligible for fine-grained revalidation inside one Cargo configuration.
use crate::{
    options::Options,
    project::Project,
    Error::{Blocked, Fault},
    Result,
};
use core_engine::digest;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

fn output(mut cmd: Command, args: &[&str]) -> Result<String> {
    let out = cmd.args(args).output().map_err(|_| Fault("TOOLCHAIN"))?;
    if !out.status.success() {
        return Err(Fault("TOOLCHAIN"));
    }
    String::from_utf8(out.stdout).map_err(|_| Fault("TOOLCHAIN"))
}
fn hash_file(p: &Path) -> Result<String> {
    fs::read(p).map(digest).map_err(|_| Fault("SNAPSHOT_IO"))
}
fn collect(dir: &Path, target: &Path, files: &mut BTreeSet<PathBuf>) -> Result<()> {
    for entry in fs::read_dir(dir).map_err(|_| Fault("SNAPSHOT_IO"))? {
        let p = entry.map_err(|_| Fault("SNAPSHOT_IO"))?.path();
        if core_verify::storage::redirected(
            &fs::symlink_metadata(&p).map_err(|_| Fault("SNAPSHOT_IO"))?,
        ) {
            return Err(Blocked("SOURCE_LINK"));
        }
        if p.is_dir() {
            if !crate::paths::same_dir(&p, target) && p.file_name().is_some_and(|x| x != ".git") {
                collect(&p, target, files)?;
            }
        } else if p.extension().is_some_and(|x| x == "rs") {
            files.insert(p);
        }
    }
    Ok(())
}

pub struct Toolchain {
    libs: crate::bare::Pins,
    rules: core_engine::Rules,
    local: Option<String>,
    binding: Value,
}
impl Toolchain {
    pub fn detect(o: &Options) -> Result<Self> {
        Self::observed(o, &mut crate::reuse::Run::default())
    }
    pub(crate) fn observed(o: &Options, meter: &mut crate::reuse::Run) -> Result<Self> {
        o.verify_tools()?;
        #[cfg(windows)]
        let compiler = if let Some(tools) = o.tools() {
            tools.compiler.clone()
        } else {
            crate::native::compiler()?
        };
        #[cfg(windows)]
        let rustc = || Command::new(&compiler);
        #[cfg(not(windows))]
        let rustc = || {
            Command::new(
                o.tools()
                    .map(|v| v.compiler.clone().into_os_string())
                    .or_else(|| env::var_os("RUSTC"))
                    .unwrap_or_else(|| "rustc".into()),
            )
        };
        let mut libs = crate::bare::Pins::new();
        let probe = meter.probes(|| {
            let version = output(rustc(), &["-vV"])?;
            let host = version
                .lines()
                .find_map(|s| s.strip_prefix("host: "))
                .ok_or(Fault("NO_HOST"))?;
            if o.bare().is_none() && o.target.as_deref().is_some_and(|t| t != host) {
                return Err(Blocked("NON_HOST_TARGET"));
            }
            let selected = o.bare().unwrap_or(host);
            let cfg = output(rustc(), &["--print", "cfg", "--target", selected])?;
            let target = if let Some(t) = o.bare() {
                let root = output(rustc(), &["--print","sysroot"])?;
                let dir = output(rustc(), &["--print","target-libdir","--target",t])?;
                let mut info=crate::bare::platform(t,&version,&cfg,&root,&dir,&mut libs)?;
                if let Some(verified)=o.tools(){
                    info["abi"]=json!(crate::stable::component(t,&root,&cfg,&mut libs)?);
                    info["toolchain"]=json!(verified.identity);
                }
                info
            } else { Value::Null };
            let cargo = output(
                Command::new(o.tools().map(|v|v.cargo.clone().into_os_string()).or_else(||env::var_os("CARGO")).unwrap_or_else(|| "cargo".into())),
                &["-Vv"],
            )?;
            Ok(json!({"host":host,"compiler":digest(&version),"cargo":digest(cargo),"cfg":digest(cfg),"platform":target}))
        })?;
        let mut flags = BTreeMap::new();
        for (k, v) in env::vars_os() {
            let key = k.to_string_lossy();
            #[cfg(windows)]
            let key = std::borrow::Cow::<str>::Owned(key.to_ascii_uppercase());
            if matches!(
                key.as_ref(),
                "RUSTFLAGS"
                    | "CARGO_ENCODED_RUSTFLAGS"
                    | "RUSTC"
                    | "RUSTC_WRAPPER"
                    | "RUSTC_WORKSPACE_WRAPPER"
            ) || key.starts_with("CARGO_BUILD_")
                || key.starts_with("CARGO_PROFILE_")
                || key.starts_with("CARGO_TARGET_") && key != "CARGO_TARGET_DIR"
            {
                let raw = v.to_string_lossy();
                if o.rules.supports_v5() && raw.contains("test") && raw.contains("--cfg")
                    || raw.contains("feature") && raw.contains("--cfg")
                    || key == "CARGO_BUILD_TARGET"
                    || key.ends_with("WRAPPER") && !raw.is_empty()
                {
                    return Err(Blocked("UNVERIFIED_COMPILER_CONFIG"));
                }
                flags.insert(key.into_owned(), digest(v.as_encoded_bytes()));
            }
        }
        #[cfg(windows)]
        flags.insert(
            "driver_identity".into(),
            digest(compiler.as_os_str().as_encoded_bytes()),
        );
        let exe = meter.image(|| hash_file(&env::current_exe().map_err(|_| Fault("SELF"))?))?;
        let mut binding = json!({"rules":o.rules.name(),"engine":env!("CARGO_PKG_VERSION"),"binary":exe,"compiler":probe["compiler"],"cargo":probe["cargo"],
            "host":probe["host"],"cfg":probe["cfg"],"flags":digest(json!(flags).to_string()),"select":o.selection()});
        if let Some(verified) = o.tools() {
            binding["stable"] = json!(verified.identity);
            libs.extend(verified.pins.clone());
        }
        if o.bare().is_some() {
            if libs.is_empty() {
                return Err(Blocked("TARGET_COMPONENT_MISSING"));
            }
            binding["platform"] = probe["platform"].clone();
        }
        Ok(Self {
            rules: o.rules,
            local: o.tools().map(|t| t.local.clone()),
            binding,
            libs,
        })
    }
}

pub struct Snapshot {
    pub libs: crate::bare::Pins,
    pub id: String,
    pub binding: Value,
    pub sources: BTreeMap<PathBuf, String>,
}
impl Project {
    pub fn snapshot(&self, tool: &Toolchain) -> Result<Snapshot> {
        let mut files = self.pinned.clone();
        #[cfg(windows)]
        if !core_engine::source_path(&self.root)
            || !core_engine::source_path(&self.root.join("Cargo.lock"))
            || files.iter().any(|path| !core_engine::source_path(path))
        {
            return Err(Blocked("SOURCE_LINK"));
        }
        files.insert(self.root.join("Cargo.toml"));
        let mut configs = Vec::new();
        let cwd = env::current_dir().map_err(|_| Fault("CWD"))?;
        let home = crate::reuse::cargo_home(&cwd);
        for base in cwd.ancestors().map(|p| p.join(".cargo")).chain(home) {
            for name in ["config.toml", "config"] {
                let path = base.join(name);
                if !path.is_file() {
                    continue;
                }
                let data = fs::read_to_string(path).map_err(|_| Fault("CONFIG_IO"))?;
                if tool.rules.supports_v5() && data.contains("--cfg") && data.contains("test")
                    || data.contains("--cfg") && data.contains("feature")
                    || data.contains("rustc-wrapper")
                    || data.contains("rustc-workspace-wrapper")
                    || data.lines().any(|l| {
                        matches!(
                            l.split_once('=').map(|(k, _)| k.trim()),
                            Some("target" | "build.target" | "rustc" | "build.rustc")
                        )
                    })
                {
                    return Err(Blocked("UNVERIFIED_COMPILER_CONFIG"));
                }
                configs.push(digest(data));
            }
        }
        let mut manifests = Vec::new();
        if let Some(local) = &tool.local {
            manifests.push((digest("stable"), local.clone()));
        }
        for p in files {
            manifests.push((digest(p.as_os_str().as_encoded_bytes()), hash_file(&p)?));
        }
        let mut identities = BTreeMap::new();
        let mut inputs = BTreeSet::new();
        for dir in &self.extra {
            if !core_engine::source_path(dir) || !dir.starts_with(&self.root) {
                return Err(Blocked("EXTRA_SOURCE"));
            }
            collect(dir, &self.target, &mut inputs)?;
        }
        for (id, u) in &self.units {
            identities.insert(
                &u.name,
                json!({"package":digest(id),"target":digest(u.src.as_os_str().as_encoded_bytes()),
                "deps":u.deps,"features":u.features,"contracts":u.contract_macro}),
            );
            collect(
                u.src.parent().ok_or(Fault("BAD_ROOT"))?,
                &self.target,
                &mut inputs,
            )?;
        }
        let mut binding = json!({"tools":tool.binding,"config":digest(json!(configs).to_string()),"units":identities,
          "graph":self.graph,"manifests":digest(json!(manifests).to_string()),"lock":hash_file(&self.root.join("Cargo.lock"))?});
        if !self.bindings.is_empty() {
            binding["l2_bindings"] = json!(self.bindings);
        }
        if tool.rules.supports_v5() {
            let mut included = BTreeSet::new();
            for path in &inputs {
                if let Ok(data) = fs::read_to_string(path) {
                    if data.contains("include_str") {
                        included.extend(core_engine::text_inputs(&self.root, path, &data));
                    }
                }
            }
            inputs.extend(
                included
                    .into_iter()
                    .filter(|p| !crate::paths::inside(p, &self.target)),
            );
        }
        let mut sources = BTreeMap::new();
        for path in inputs {
            if path.to_str().is_none() {
                return Err(Blocked("SOURCE_ENCODING"));
            }
            sources.insert(path.clone(), hash_file(&path)?);
        }
        if let Some(ref p) = self.policy {
            binding["governance"] = p.binding(&binding, &sources, &self.root)?;
        }
        let id = format!("s_{}", digest(json!([binding, sources]).to_string()));
        Ok(Snapshot {
            libs: tool.libs.clone(),
            id,
            binding,
            sources,
        })
    }
}
