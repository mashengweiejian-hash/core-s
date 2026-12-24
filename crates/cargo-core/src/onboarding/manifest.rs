use super::*;
use std::path::Component;

// Preserve the complete input. A valid change is exactly one new dependency.
pub(super) struct Plan {
    pub dir: PathBuf,
    pub original: String,
    pub doc: Value,
    pub workspace: PathBuf,
    pub workspace_doc: Value,
    pub workspace_hash: String,
}

pub(super) fn read(path: &Path) -> Result<String> {
    if !path.is_file() || !core_engine::source_path(path) {
        return Err(Blocked("MANIFEST_PATH"));
    }
    fs::read_to_string(path).map_err(|_| Blocked("READ_MANIFEST"))
}

fn parse(text: &str) -> Result<Value> {
    toml::from_str(text).map_err(|_| Blocked("INVALID_MANIFEST"))
}

pub(super) fn path(o: &Options) -> Result<PathBuf> {
    let cwd = std::env::current_dir().map_err(|_| Blocked("CWD"))?;
    let path = if let Some(s) = &o.manifest {
        let p = cwd.join(s);
        if p.file_name() != Some("Cargo.toml".as_ref()) {
            return Err(Blocked("MANIFEST_PATH"));
        }
        let parent = p.parent().ok_or(Blocked("MANIFEST_PATH"))?;
        // Allow native /var and /private/var spellings, never an aliased manifest.
        for component in parent.ancestors() {
            #[cfg(target_os = "macos")]
            if matches!(component.to_str(), Some("/var" | "/tmp")) {
                continue;
            }
            let meta = component
                .symlink_metadata()
                .map_err(|_| Blocked("MANIFEST_PATH"))?;
            if meta.is_symlink() {
                return Err(Blocked("MANIFEST_PATH"));
            }
            #[cfg(windows)]
            {
                use std::os::windows::fs::MetadataExt;
                if meta.file_attributes() & 0x400 != 0 {
                    return Err(Blocked("MANIFEST_PATH"));
                }
            }
        }
        parent
            .canonicalize()
            .map_err(|_| Blocked("MANIFEST_PATH"))?
            .join("Cargo.toml")
    } else {
        if !core_engine::source_path(&cwd) {
            return Err(Blocked("MANIFEST_PATH"));
        }
        // Use the same Windows path form for the manifest and the SDK.
        cwd.canonicalize()
            .map_err(|_| Blocked("MANIFEST_PATH"))?
            .ancestors()
            .map(|p| p.join("Cargo.toml"))
            .find(|p| p.exists())
            .ok_or(Blocked("NO_MANIFEST"))?
    };
    Ok(path)
}

impl Plan {
    pub fn load(path: &Path) -> Result<Self> {
        let dir = path.parent().ok_or(Blocked("MANIFEST_PATH"))?.to_owned();
        let original = read(path)?;
        let doc = parse(&original)?;
        let mut workspace = dir.clone();
        let mut workspace_doc = doc.clone();
        let mut workspace_hash = core_engine::digest(&original);
        if doc["workspace"].is_null() {
            if !doc["package"]["workspace"].is_null() {
                return Err(Blocked("EXPLICIT_WORKSPACE_PATH"));
            }
            for parent in dir.ancestors().skip(1) {
                let file = parent.join("Cargo.toml");
                if !file.exists() {
                    continue;
                }
                let text = read(&file)?;
                let other = parse(&text)?;
                if other["workspace"].is_object() {
                    workspace = parent.to_owned();
                    workspace_doc = other;
                    workspace_hash = core_engine::digest(text);
                }
                if workspace != dir {
                    break;
                }
            }
        }
        Ok(Self {
            dir,
            original,
            doc,
            workspace,
            workspace_doc,
            workspace_hash,
        })
    }

    pub fn field(&self, name: &str) -> &Value {
        let item = &self.doc["package"][name];
        if item["workspace"] == true {
            &self.workspace_doc["workspace"]["package"][name]
        } else {
            item
        }
    }

    pub fn dependency(&self, sdk: Option<&str>) -> Result<(String, String)> {
        if !self.doc["package"]["name"].is_string() {
            return Err(Blocked("SELECT_PACKAGE_MANIFEST"));
        }
        for table in [&self.doc, &self.workspace_doc] {
            if !table["patch"].is_null() || !table["replace"].is_null() {
                return Err(Blocked("DEPENDENCY_OVERRIDE"));
            }
        }
        if conflicts(&self.doc, true) || conflicts(&self.workspace_doc["workspace"], false) {
            return Err(Blocked("SDK_CONFLICT"));
        }
        let existing = &self.doc["dependencies"]["core-contracts"];
        let installed = existing.is_object();
        let user_path = sdk.map(PathBuf::from);
        let locate = |p: &Path| p.canonicalize().map_err(|_| Blocked("SDK_NOT_FOUND"));
        let dir = if installed {
            let p = existing["path"].as_str().ok_or(Blocked("SDK_CONFLICT"))?;
            if existing
                .as_object()
                .unwrap()
                .keys()
                .any(|k| !matches!(k.as_str(), "path" | "version" | "default-features"))
            {
                return Err(Blocked("SDK_CONFLICT"));
            }
            let path = locate(&self.dir.join(p))?;
            if let Some(other) = user_path {
                require_same_sdk(&path, &locate(&other)?)?;
            }
            path
        } else if !existing.is_null() {
            return Err(Blocked("SDK_CONFLICT"));
        } else if let Some(p) = user_path {
            locate(&p)?
        } else {
            std::env::current_exe()
                .ok()
                .and_then(|p| {
                    p.ancestors()
                        .skip(1)
                        .take(4)
                        .map(|d| d.join("crates/core-contracts"))
                        .find(|d| d.is_dir())
                })
                .ok_or(Blocked("SDK_NOT_FOUND"))?
                .canonicalize()
                .map_err(|_| Blocked("SDK_NOT_FOUND"))?
        };
        let version = crate::trust::source_sdk(&dir)?;
        if installed {
            if !existing["version"].is_null() && existing["version"] != format!("={version}") {
                return Err(Blocked("SDK_CONFLICT"));
            }
            return Ok((version.to_owned(), String::new()));
        }
        if version != env!("CARGO_PKG_VERSION") {
            return Err(Blocked("SDK_VERSION"));
        }
        let rel = relative(&self.dir, &dir)?;
        // Check the spelling Cargo will receive, including the paired spec crate.
        require_same_sdk(&dir, &locate(&self.dir.join(&rel))?)?;
        let patch = addition(&self.original, &self.doc, &rel, version)?;
        Ok((version.to_owned(), patch))
    }
}

fn conflicts(doc: &Value, direct: bool) -> bool {
    for table in [
        "dependencies",
        "build-dependencies",
        "dev-dependencies",
        "build_dependencies",
        "dev_dependencies",
    ] {
        if let Some(map) = doc[table].as_object() {
            for (name, spec) in map {
                let actual = spec["package"].as_str().unwrap_or(name);
                if (name.replace('-', "_") == "core_contracts" || actual == "core-contracts")
                    && !(direct
                        && name == "core-contracts"
                        && actual == name
                        && table == "dependencies")
                {
                    return true;
                }
            }
        }
    }
    doc["target"]
        .as_object()
        .is_some_and(|t| t.values().any(|v| conflicts(v, false)))
}

pub(super) fn local_file(dir: &Path, rel: &str) -> Result<PathBuf> {
    if !Path::new(rel)
        .components()
        .all(|c| matches!(c, Component::Normal(_) | Component::CurDir))
    {
        return Err(Blocked("OUTSIDE_PACKAGE"));
    }
    let f = dir.join(rel);
    if !f.is_file() || !core_engine::source_path(&f) {
        return Err(Blocked("LIB_REQUIRED"));
    }
    Ok(f)
}

// On macOS a mounted data volume can have two canonical spellings.
// Compare directory objects, never normalized strings or volume labels.
#[cfg(unix)]
fn directory_id(path: &Path) -> Result<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    let meta = fs::symlink_metadata(path).map_err(|_| Blocked("SDK_PATH"))?;
    if !meta.is_dir() {
        return Err(Blocked("SDK_PATH"));
    }
    Ok((meta.dev(), meta.ino()))
}

// Both inputs already use canonical paths. Keep the existing exact Windows
// prefix and reparse-point restrictions (including rejection across drives).
#[cfg(not(unix))]
fn directory_id(path: &Path) -> Result<&Path> {
    if !path.is_absolute() {
        return Err(Blocked("SDK_PATH"));
    }
    Ok(path)
}

fn require_same_sdk(requested: &Path, resolved: &Path) -> Result<()> {
    if directory_id(requested)? != directory_id(resolved)? {
        return Err(Blocked("SDK_CONFLICT"));
    }
    if requested != resolved {
        let left = requested.with_file_name("core-spec");
        let right = resolved.with_file_name("core-spec");
        if directory_id(&left)? != directory_id(&right)? {
            return Err(Blocked("SDK_CONFLICT"));
        }
    }
    if crate::trust::source_sdk(requested)? != crate::trust::source_sdk(resolved)? {
        return Err(Blocked("SDK_CONFLICT"));
    }
    Ok(())
}

fn relative(from: &Path, to: &Path) -> Result<String> {
    let mut parents = BTreeMap::new();
    for ancestor in to.ancestors().filter(|p| p.is_absolute()) {
        parents.entry(directory_id(ancestor)?).or_insert(ancestor);
    }
    for (up, ancestor) in from.ancestors().filter(|p| p.is_absolute()).enumerate() {
        if let Some(common) = parents.get(&directory_id(ancestor)?) {
            let tail = to.strip_prefix(common).map_err(|_| Blocked("SDK_PATH"))?;
            let mut path = PathBuf::new();
            for _ in 0..up {
                path.push("..");
            }
            path.push(tail);
            let s = path.to_str().ok_or(Blocked("SDK_PATH"))?;
            if s.is_empty() || s.contains(['\n', '\r']) {
                return Err(Blocked("SDK_PATH"));
            }
            return Ok(if cfg!(windows) {
                s.replace('\\', "/")
            } else {
                s.to_owned()
            });
        }
    }
    Err(Blocked("SDK_DIFFERENT_VOLUME"))
}

fn addition(old: &str, doc: &Value, path: &str, version: &str) -> Result<String> {
    let nl = if old.contains("\r\n") { "\r\n" } else { "\n" };
    let head = if old.ends_with('\n') { "" } else { nl };
    let pin = format!("={version}");
    let patch = format!(
        "{head}[dependencies.core-contracts]{nl}version = \"{pin}\"{nl}path = {}{nl}",
        json!(path)
    );
    let mut wanted = doc.clone();
    if !wanted["dependencies"].is_null() && !wanted["dependencies"].is_object() {
        return Err(Blocked("SDK_CONFLICT"));
    }
    wanted["dependencies"]["core-contracts"] = json!({"path":path,"version":pin});
    if parse(&format!("{old}{patch}"))? != wanted {
        return Err(Blocked("SDK_CONFLICT"));
    }
    Ok(patch)
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    #[test]
    fn volume_boundary_never_emits_absolute_sdk_paths() {
        let base = Path::new(r"\\?\C:\project");
        let sdk = Path::new(r"\\?\D:\sdk\core-contracts");
        assert!(matches!(
            relative(base, sdk),
            Err(Blocked("SDK_DIFFERENT_VOLUME"))
        ));
        assert!(
            matches!(relative(base,Path::new(r"\\?\C:\sdk\core-contracts")),Ok(s) if s=="../sdk/core-contracts")
        );
    }
}
