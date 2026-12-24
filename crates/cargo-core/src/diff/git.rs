//! Export only committed, ordinary blobs. No checkout, filters, attributes,
//! submodules, worktree registration, branch switches or lazy fetches.
use super::*;
use std::{
    fs::{self, File},
    io::{self, BufRead, BufReader, Read, Write},
    process::{Command, Stdio},
    time::{SystemTime, UNIX_EPOCH},
};

fn git() -> Command {
    let mut c = Command::new("git");
    c.args(["--no-optional-locks", "--no-replace-objects", "--no-pager"])
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .stdin(Stdio::null())
        .stderr(Stdio::null());
    c
}
fn get(args: &[&str]) -> Result<String> {
    let out = git().args(args).output().map_err(|_| Fault("GIT_START"))?;
    if !out.status.success() {
        return Err(Blocked("REVISION_UNAVAILABLE"));
    }
    String::from_utf8(out.stdout).map_err(|_| Blocked("GIT_ENCODING"))
}
pub(super) fn resolve(name: &str) -> Result<String> {
    if name.contains([':', '\n', '\r']) || name.starts_with('-') {
        return Err(Blocked("BAD_REVISION"));
    }
    let s = get(&[
        "rev-parse",
        "--verify",
        "--end-of-options",
        &format!("{name}^{{commit}}"),
    ])?;
    let s = s.trim();
    if !matches!(s.len(), 40 | 64) || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(Fault("GIT_ID"));
    }
    Ok(s.to_owned())
}
pub(super) fn root() -> Result<PathBuf> {
    let root = get(&["rev-parse", "--show-toplevel"])?;
    Path::new(root.trim_end_matches(['\r', '\n']))
        .canonicalize()
        .map_err(|_| Blocked("NO_WORKTREE"))
}

pub(super) struct Scratch(pub PathBuf);
impl Scratch {
    pub fn create(root: &Path) -> Result<Self> {
        let parent = std::env::temp_dir()
            .canonicalize()
            .map_err(|_| Fault("TEMP"))?;
        if crate::paths::inside(&parent, root) {
            return Err(Blocked("TEMP_INSIDE_WORKTREE"));
        }
        let t = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Fault("CLOCK"))?
            .as_nanos();
        let path = parent.join(format!("core-diff-{}-{t}", std::process::id()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            fs::DirBuilder::new()
                .mode(0o700)
                .create(&path)
                .map_err(|_| Fault("TEMP"))?;
        }
        #[cfg(not(unix))]
        fs::create_dir(&path).map_err(|_| Fault("TEMP"))?;
        Ok(Self(path))
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn safe(path: &str) -> bool {
    path.split('/').all(|n| {
        !matches!(n, "" | "." | "..")
            && !n.eq_ignore_ascii_case(".git")
            && !n.contains(['\\', ':', '\r', '\n'])
            && !n.ends_with(['.', ' '])
    })
}
fn copy_blobs(repo: &Path, entries: &str, mut send: impl Write, read: impl Read) -> Result<()> {
    let ioerr = |_: io::Error| Fault("EXPORT_IO");
    let mut read = BufReader::new(read);
    for entry in entries.split_terminator('\0') {
        let (meta, path) = entry.split_once('\t').ok_or(Fault("GIT_TREE"))?;
        let Some(oid) = meta
            .strip_prefix("100644 blob ")
            .or_else(|| meta.strip_prefix("100755 blob "))
        else {
            return Err(Blocked("LINK_OR_SUBMODULE"));
        };
        if !safe(path) || !oid.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(Blocked("UNSAFE_TREE"));
        }
        let file = repo.join(path);
        fs::create_dir_all(file.parent().ok_or(Fault("EXPORT_IO"))?).map_err(ioerr)?;
        let mut output = File::create_new(file).map_err(|_| Blocked("EXPORT_COLLISION"))?;
        writeln!(send, "{oid}").map_err(ioerr)?;
        let mut line = String::new();
        read.read_line(&mut line).map_err(ioerr)?;
        let len = line
            .trim_end()
            .strip_prefix(&format!("{oid} blob "))
            .and_then(|s| s.parse::<u64>().ok())
            .ok_or(Blocked("BLOB_UNAVAILABLE"))?;
        let mut end = [0];
        if io::copy(&mut read.by_ref().take(len), &mut output).map_err(ioerr)? != len
            || read.read_exact(&mut end).is_err()
            || end != *b"\n"
        {
            return Err(Fault("EXPORT_TRUNCATED"));
        }
        #[cfg(unix)]
        if meta.starts_with("100755") {
            use std::os::unix::fs::PermissionsExt;
            output
                .set_permissions(fs::Permissions::from_mode(0o700))
                .map_err(ioerr)?;
        }
    }
    Ok(())
}
pub(super) fn export(repo: &Path, id: &str) -> Result<()> {
    fs::create_dir_all(repo).map_err(|_| Fault("EXPORT_DIR"))?;
    let list = get(&["ls-tree", "-r", "-z", "--full-tree", id])?;
    let mut child = git()
        .args(["cat-file", "--batch"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|_| Fault("GIT_START"))?;
    let result = copy_blobs(
        repo,
        &list,
        child.stdin.take().ok_or(Fault("PIPE"))?,
        child.stdout.take().ok_or(Fault("PIPE"))?,
    );
    let status = child.wait().map_err(|_| Fault("GIT_WAIT"))?;
    result?;
    if !status.success() {
        return Err(Blocked("BLOB_UNAVAILABLE"));
    }
    Ok(())
}
