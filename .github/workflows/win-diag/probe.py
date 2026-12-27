"""Instrument only a fresh, untracked Windows scratch copy. No changes to the checkout."""
from hashlib import sha256
import os
from pathlib import Path
import sys

# Each timer charges only its own span less all closed nested intervals. There is a
# single thread running Session::run in each worker. No file or console I/O here.
TRACE = r'''
pub mod win_diag {
    use std::{cell::RefCell, collections::BTreeMap, time::Instant};
    type Label = &'static str;
    #[derive(Default)]
    struct Log {
        charged: u64,
        active: Label,
        values: BTreeMap<Label, [u64; 2]>,
    }
    std::thread_local! {
        static LOG: RefCell<Log> = RefCell::new(Log::default());
    }
    pub struct Span {
        start: Instant,
        before: u64,
        name: Label,
        parent: Label,
    }
    pub fn span(name: Label) -> Span {
        LOG.with(|cell| {
            let mut log = cell.borrow_mut();
            let parent = std::mem::replace(&mut log.active, name);
            Span { start: Instant::now(), before: log.charged, parent, name }
        })
    }
    pub fn snapshot() -> Span {
        let second = LOG.with(|cell| cell.borrow().values.contains_key("snapshot_initial"));
        span(if second { "snapshot_final" } else { "snapshot_initial" })
    }
    pub fn state(pending: Label, commit: Label) -> Span {
        let first = LOG.with(|cell| cell.borrow().active == "pending_encode");
        span(if first { pending } else { commit })
    }
    impl Drop for Span {
        fn drop(&mut self) {
            let elapsed = self.start.elapsed().as_nanos() as u64;
            LOG.with(|cell| {
                let mut log = cell.borrow_mut();
                let exclusive = elapsed - (log.charged - self.before);
                log.active = self.parent;
                log.charged += exclusive;
                let v = log.values.entry(self.name).or_default();
                v[0] += exclusive;
                v[1] += 1;
            });
        }
    }
    pub fn report() -> serde_json::Value {
        LOG.with(|cell| serde_json::to_value(&cell.borrow().values).unwrap())
    }
}
'''

def instrument(root):
    assert sys.platform == "win32" and os.environ["CORE_HOST"] == "github-hosted"
    assert root == Path(os.environ["RUNNER_TEMP"]).resolve() / "d7"
    assert not (root / ".git").exists() and not root.is_relative_to(Path.cwd().resolve())
    changes = {}
    prefix = "crates/cargo-core/src/"
    def apply(name, edits, extra=""):
        p = root / name
        assert p == p.resolve(strict=True) and p.stat().st_nlink == 1
        before = p.read_bytes()
        text = before.decode()
        for pattern, replacement in edits:
            assert text.count(pattern) == 1, (name, pattern[:40], text.count(pattern))
            text = text.replace(pattern, replacement)
        new = (text + extra).encode()
        p.write_bytes(new)
        changes[name] = [sha256(x).hexdigest() for x in (before, new)]
    def begin(label):
        return 'let _diag_' + label + ' = core_verify::storage::win_diag::span("' + label + '");\n'
    def at(anchor, label):
        return anchor, anchor + "\n" + begin(label)
    def before(anchor, label):
        return anchor, begin(label) + anchor
    def between(start, end, label):
        return [before(start,label), (end, 'drop(_diag_' + label + ');\n' + end)]
    def state(start, end, label):
        return [(start, 'let _io_' + label + ' = win_diag::state("pending_' + label +
                 '","commit_' + label + '");\n' + start),
                (end, 'drop(_io_' + label + ');\n' + end)]

    # Store::begin reads the previous state *before* the pending marker.
    apply("crates/core-verify/src/storage.rs", [
        *state("let dir = path.parent()", "let mut file = File::create_new(&tmp)?;", "prepare"),
        *state("let mut file = File::create_new(&tmp)?;", "file.sync_all()?;", "write"),
        *state("file.sync_all()?;", "drop(file);", "sync_all"),
        *state("drop(file);", "staged();", "close"),
        *state("if let Err(err) = fs::rename(&tmp, path)", "    #[cfg(unix)]\n    File::open(dir)", "rename"),
    ], TRACE)
    apply(prefix+"store.rs", [
        at("pub fn existing(target: &Path, root: &Path) -> Option<Self> {", "lease_fast"),
        at("pub fn open(target: &Path, root: &Path) -> Result<Self> {", "lease_open"),
        at("fn read(&self, s: &Snapshot) -> (&'static str, Value) {", "prior_read"),
        at("let previous = self.read(s);", "pending_encode"),
        at("pub fn commit(&self, s: &Snapshot, db: &Value, change: &Value, serving: bool) -> Result<()> {",
           "commit_encode"),
    ])
    apply(prefix+"snapshot.rs", [
        ("let mut files = self.pinned.clone();",
         "let _diag_snapshot = core_verify::storage::win_diag::snapshot();\n        let mut files = self.pinned.clone();"),
    ])
    apply(prefix+"serve/inputs.rs", [
        at("pub(crate) fn pins(project: &Project, s: &Snapshot) -> crate::Result<Value> {", "pins"),
    ])
    apply(prefix+"main.rs", [
        *between("self.analysis = core_engine::check_with_operations(", "if let Err(e) = binding::validate", "engine"),
        before("if let Err(e) = binding::validate", "binding"),
        before("self.preview = preview::verify", "preview"),
        *between("if let Some(store) = store {", 'if success && matches!(o.command.as_str(), "verify" | "replay")',
                 "publication_and_unlock"),
    ])
    # The original compile timer encloses Channel::open, dispatch, validation
    # and Drop. Capture the wrapper there; never subtract it from worker_other.
    apply(prefix+"native/windows.rs", [
        at("pub fn open(target: &Path, id: &str) -> Result<Self> {", "wrapper_setup"),
        *between("let source = fs::read(env::current_exe()", "let mut dst = File::options()", "wrapper_source"),
        *between("let mut dst = File::options()", "io::Write::write_all(&mut dst", "wrapper_create"),
        *between("io::Write::write_all(&mut dst", "// This image is consumed", "wrapper_write"),
        before("dst.sync_all().map_err(io_err)?;", "wrapper_sync_all"),
        *between("drop(dst);", "let mut image = File::options()", "wrapper_close"),
        before("let mut image = File::options()", "wrapper_reread"),
        at("pub fn configure(&self, cmd: &mut Command) {", "wrapper_config"),
        at("fn drop(&mut self) {", "wrapper_cleanup"),
    ])
    apply(prefix+"build.rs", [
        before("let mut built = BTreeSet::new();", "artifact_validation"),
        ("crate::timed::output(cmd, o).map_err",
         'let _diag_child = core_verify::storage::win_diag::span(if args[0] == "check" '
         '{ "cargo_process" } else { "metadata_process" });\n    crate::timed::output(cmd, o).map_err'),
    ])
    apply(prefix+"reuse.rs", [
        ('"process":0},', '"process":0},"detail":core_verify::storage::win_diag::report(),'),
    ])
    return changes
