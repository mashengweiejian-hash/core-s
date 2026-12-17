//! Single writer, one active generation per workspace. A durable tombstone
//! precedes checking. Orphan staging files are never considered for reading.
use crate::{snapshot::Snapshot, Error::Fault, Result};
use core_engine::digest;
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::Write,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

pub struct Store {
    dir: PathBuf,
    _lock: File,
}
fn io<T>(v: std::io::Result<T>) -> Result<T> {
    v.map_err(|_| Fault("CACHE_IO"))
}
impl Store {
    pub fn open(target: &Path, root: &Path) -> Result<Self> {
        let dir = target
            .join("core/v1")
            .join(digest(root.as_os_str().as_encoded_bytes()));
        io(fs::create_dir_all(&dir))?;
        let lock = io(File::options()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(dir.join("writer.lock")))?;
        io(lock.lock())?;
        Ok(Self { dir, _lock: lock })
    }
    fn replace(&self, data: &Value) -> Result<()> {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Fault("CLOCK"))?
            .as_nanos();
        let tmp = self
            .dir
            .join(format!("stage-{}-{nonce}.tmp", std::process::id()));
        let mut output = io(File::create_new(&tmp))?;
        io(output.write_all(data.to_string().as_bytes()))?;
        io(output.sync_all())?;
        io(fs::rename(tmp, self.dir.join("state.json")))?;
        io(io(File::open(&self.dir))?.sync_all())
    }
    fn read(&self, s: &Snapshot) -> (&'static str, Value) {
        let bad = ("corrupt", Value::Null);
        let file = self.dir.join("state.json");
        if !file.exists() {
            return ("empty", Value::Null);
        }
        if file.is_symlink() {
            return bad;
        }
        let Ok(data) = fs::read(file) else { return bad };
        let Ok(v) = serde_json::from_slice::<Value>(&data) else {
            return bad;
        };
        if v["status"] == "pending" {
            return ("interrupted", Value::Null);
        }
        if v["status"] == "revoked" {
            return ("revoked", Value::Null);
        }
        let p = &v["payload"];
        if v["sha256"] != digest(p.to_string())
            || p["schema"] != "core.cache.v1"
            || p["status"] != "PASS"
            || !p["database"]["symbols"].is_object()
            || !p["database"]["ledger"]["roots"].is_object()
        {
            return bad;
        }
        if p["binding"] != s.binding {
            return ("configuration", Value::Null);
        }
        (
            if p["snapshot"] == s.id {
                "same"
            } else {
                "changed"
            },
            p.clone(),
        )
    }
    pub fn begin(&self, s: &Snapshot) -> Result<(&'static str, Value)> {
        let previous = self.read(s);
        self.replace(&json!({"status":"pending","snapshot":s.id}))?;
        Ok(previous)
    }
    pub fn revoke(&self, s: &Snapshot) -> Result<()> {
        self.replace(&json!({"status":"revoked","snapshot":s.id}))
    }
    pub fn commit(&self, s: &Snapshot, db: &Value, change: &Value) -> Result<()> {
        let p = json!({"schema":"core.cache.v1","status":"PASS","snapshot":s.id,"binding":s.binding,
            "sources":digest(json!(s.sources).to_string()),"database":db,"change":change});
        self.replace(&json!({"sha256":digest(p.to_string()),"payload":p}))
    }
}
