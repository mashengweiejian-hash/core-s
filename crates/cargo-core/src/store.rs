//! Single writer, one active generation per workspace. A durable tombstone
//! precedes checking. Orphan staging files are never considered for reading.
use crate::{snapshot::Snapshot, Error::Fault, Result};
use core_engine::digest;
use core_verify::storage;
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    path::{Path, PathBuf},
};

pub struct Store {
    dir: PathBuf,
    _lock: File,
}
fn io<T>(v: std::io::Result<T>) -> Result<T> {
    v.map_err(|_| Fault("CACHE_IO"))
}
impl Store {
    /// Speculative acquisition is deliberately non-creating and non-blocking.
    /// A miss takes the normal Cargo discovery path including its writer lock.
    pub fn existing(target: &Path, root: &Path) -> Option<Self> {
        let dir = target
            .join("core/v1")
            .join(digest(root.as_os_str().as_encoded_bytes()));
        storage::directory(&dir, false).ok()?;
        let path = dir.join("writer.lock");
        if !storage::regular(&path).ok()? {
            return None;
        }
        let mut opts = File::options();
        opts.read(true).write(true);
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            opts.custom_flags(0x0020_0000).share_mode(3);
        }
        let lock = opts.open(path).ok()?;
        if storage::redirected(&lock.metadata().ok()?) {
            return None;
        }
        lock.try_lock().ok()?;
        Some(Self { dir, _lock: lock })
    }

    pub fn open(target: &Path, root: &Path) -> Result<Self> {
        let dir = target
            .join("core/v1")
            .join(digest(root.as_os_str().as_encoded_bytes()));
        io(storage::directory(&dir, true))?;
        let lock = io(storage::lock(&dir.join("writer.lock")))?;
        Ok(Self { dir, _lock: lock })
    }
    fn replace(&self, data: &Value) -> Result<()> {
        io(storage::publish(
            &self.dir.join("state.json"),
            data.to_string().as_bytes(),
        ))
    }
    fn read(&self, s: &Snapshot) -> (&'static str, Value) {
        let bad = ("corrupt", Value::Null);
        let file = self.dir.join("state.json");
        match storage::regular(&file) {
            Ok(false) => return ("empty", Value::Null),
            Ok(true) => (),
            Err(_) => return bad,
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
    pub fn commit(&self, s: &Snapshot, db: &Value, change: &Value, serving: bool) -> Result<()> {
        let p = json!({"schema":"core.cache.v1","status":"PASS","snapshot":s.id,"binding":s.binding,
            "sources":digest(json!(s.sources).to_string()),"database":db,"change":change});
        let data = json!({"sha256":digest(p.to_string()),"payload":p});
        io(storage::publish_staged(
            &self.dir.join("state.json"),
            data.to_string().as_bytes(),
            || {
                if serving {
                    crate::serve::barrier("commit", None);
                }
            },
        ))
    }
}
