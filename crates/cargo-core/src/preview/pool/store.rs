//! Single-volume publication. No path from a manifest is used during eviction.
//! The per-user lock covers reservation, publication and validation. Readers
//! retain a shared lease while extracting. Contention falls back to cold Cargo.
use super::*;
use std::io::{Read, Write};

const LIMIT: u64 = 1 << 30;
pub(super) const ITEM: u64 = 96 << 20;
const RESERVED: u64 = 4096;
const MARKER: &str = "CORE-S-DEPENDENCIES-1";

pub(super) struct Pool {
    data: PathBuf,
    pins: PathBuf,
    lease: File,
}

struct Item {
    name: String,
    identity: String,
    bytes: u64,
    hash: String,
}

fn valid(name: &str) -> bool {
    name.len() == 128
        && name
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn create(p: &Path, data: &[u8]) -> Option<(File, String)> {
    let mut f = os::open(p, true)?;
    let id = os::record(&f, false)?;
    f.write_all(data).ok()?;
    f.sync_all().ok()?;
    os::seal(&f)?;
    require(os::record(&f, true)? == id)?;
    Some((f, id))
}

pub(super) fn read(p: &Path, max: u64) -> Option<(Vec<u8>, String)> {
    require(storage::regular(p).ok()?)?;
    let f = os::open(p, false)?;
    let id = os::record(&f, true)?;
    let size = f.metadata().ok()?.len();
    require(size <= max)?;
    let mut bytes = Vec::with_capacity(size as usize);
    (&f).take(max + 1).read_to_end(&mut bytes).ok()?;
    require(size == bytes.len() as u64 && os::record(&f, true)? == id)?;
    let now = os::open(p, false)?;
    require(os::record(&now, true)? == id)?;
    Some((bytes, id))
}

fn can_reserve(used: u64) -> bool {
    used <= LIMIT - ITEM - RESERVED
}

impl Pool {
    pub fn open(home: &Path, root: &Path, target: &Path) -> Option<Self> {
        storage::directory(home, false).ok()?;
        let pins = home.join(".core-s-pins-v1");
        let data = home.join(".core-s-material-v1");
        for path in [&pins, &data] {
            for user in [root, target] {
                // Also handle case aliases and alternate drive spellings conservatively.
                #[cfg(target_os = "macos")]
                require(!crate::paths::inside(path, user) && !crate::paths::inside(user, path))?;
                let a = path.to_str()?.replace('\\', "/").to_lowercase();
                let b = user.to_str()?.replace('\\', "/").to_lowercase();
                require(!Path::new(&a).starts_with(&b) && !Path::new(&b).starts_with(&a))?;
            }
            os::directory(path)?;
        }
        let lock = pins.join("lease");
        let lease = if storage::regular(&lock).ok()? {
            os::open(&lock, false)?
        } else {
            let (file, _) = create(&lock, MARKER.as_bytes())?;
            drop(file);
            os::open(&lock, false)?
        };
        let identity = os::record(&lease, true)?;
        lease.try_lock_shared().ok()?;
        let (tag, id) = read(&lock, 128)?;
        require(tag == MARKER.as_bytes() && id == identity)?;
        let pool = Self { pins, data, lease };
        if storage::regular(&pool.pins.join("pending")).ok()? {
            pool.exclusive()?;
            pool.recover()?;
            pool.lease.unlock().ok()?;
            pool.lease.try_lock_shared().ok()?;
        }
        Some(pool)
    }
    fn exclusive(&self) -> Option<()> {
        self.lease.unlock().ok()?;
        self.lease.try_lock().ok()
    }
    fn receipt(&self, name: &str) -> Option<Item> {
        require(valid(name))?;
        let (bytes, _) = read(&self.pins.join(name), RESERVED)?;
        let txt = std::str::from_utf8(&bytes).ok()?;
        let mut fields = txt.split(' ');
        require(fields.next()? == MARKER && fields.next()? == name)?;
        let identity = fields.next()?.to_owned();
        let bytes = fields.next()?.parse::<u64>().ok()?;
        let hash = fields.next()?.to_owned();
        require(hash.len() == 64 && bytes <= ITEM && fields.next().is_none())?;
        Some(Item {
            name: name.into(),
            identity,
            bytes,
            hash,
        })
    }
    fn fetch(&self, entry: &Item) -> Option<Vec<u8>> {
        let (bytes, id) = read(&self.data.join(&entry.name), entry.bytes)?;
        require(
            id == entry.identity
                && bytes.len() as u64 == entry.bytes
                && digest(&bytes) == entry.hash,
        )?;
        Some(bytes)
    }
    fn inventory(&self) -> Option<(u64, Vec<Item>)> {
        let mut total = RESERVED;
        let mut own = Vec::new();
        let mut names = BTreeSet::new();
        for path in [&self.pins, &self.data] {
            for file in fs::read_dir(path).ok()? {
                let file = file.ok()?;
                let name = file.file_name().into_string().ok()?;
                if path == &self.pins && name == "lease" {
                    continue;
                }
                require(storage::regular(&file.path()).ok()?)?;
                let size = file.metadata().ok()?.len();
                total = total.checked_add(size.max(RESERVED))?;
                require(total <= LIMIT)?;
                if path == &self.pins {
                    let entry = self.receipt(&name)?;
                    names.insert(name);
                    own.push(entry);
                } else {
                    require(names.remove(&name))?;
                }
            }
        }
        require(names.is_empty())?;
        Some((total, own))
    }
    // An interrupted new write is discarded only when an independent
    // private journal identifies the exact file. Never delete by glob.
    fn recover(&self) -> Option<()> {
        let pending = self.pins.join("pending");
        if !storage::regular(&pending).ok()? {
            return Some(());
        }
        let (bytes, _) = read(&pending, RESERVED)?;
        let text = std::str::from_utf8(&bytes).ok()?;
        let fields: Vec<_> = text.split(' ').collect();
        require(fields.len() == 5 && fields[0] == MARKER && valid(fields[1]))?;
        let payload = self.data.join(fields[1]);
        require(!storage::regular(&self.pins.join(fields[1])).ok()?)?;
        if storage::regular(&payload).ok()? {
            let f = os::open(&payload, false)?;
            require(os::record(&f, f.metadata().ok()?.permissions().readonly())? == fields[2])?;
            drop(f);
            os::remove(&payload)?;
        }
        os::remove(&pending)
    }
    fn retire(&self, entry: &Item) -> Option<()> {
        // Never reclaim unknown, redirected, replaced or altered material.
        self.fetch(entry)?;
        fs::rename(self.pins.join(&entry.name), self.pins.join("pending")).ok()?;
        self.recover()
    }
    pub fn obtain(
        &self,
        key: &str,
        make: impl FnOnce() -> Option<Vec<u8>>,
    ) -> Option<(Vec<u8>, bool)> {
        require(valid(key))?;
        if storage::regular(&self.pins.join(key)).ok()? {
            return Some((self.fetch(&self.receipt(key)?)?, true));
        }
        self.exclusive()?;
        if storage::regular(&self.pins.join(key)).ok()? {
            return Some((self.fetch(&self.receipt(key)?)?, true));
        }
        self.recover()?;
        let (used, items) = self.inventory()?;
        require(can_reserve(used))?;
        let mut previous: Vec<_> = items
            .iter()
            .filter(|x| x.name.starts_with(&key[..64]))
            .collect();
        require(previous.len() <= 2)?;
        if previous.len() == 2 {
            previous.sort_by_key(|e| {
                fs::metadata(self.pins.join(&e.name))
                    .and_then(|m| m.modified())
                    .ok()
            });
            self.retire(previous[0])?;
        }
        let bytes = make()?;
        require(bytes.len() as u64 <= ITEM)?;
        let payload = self.data.join(key);
        let pin = self.pins.join(key);
        let mut file = os::open(&payload, true)?;
        let id = os::record(&file, false)?;
        let receipt = format!("{MARKER} {key} {id} {} {}", bytes.len(), digest(&bytes));
        let stage = self.pins.join("pending");
        drop(create(&stage, receipt.as_bytes())?);
        file.write_all(&bytes).ok()?;
        file.sync_all().ok()?;
        os::seal(&file)?;
        require(os::record(&file, true)? == id)?;
        drop(file);
        // Committing the independent receipt is the only publication point.
        require(!storage::regular(&pin).ok()? && !pin.try_exists().ok()?)?;
        fs::rename(stage, &pin).ok()?;
        Some((self.fetch(&self.receipt(key)?)?, false))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reserve_in_flight_before_compilation() {
        assert!(can_reserve(LIMIT - ITEM - RESERVED));
        assert!(!can_reserve(LIMIT - ITEM - RESERVED + 1));
        assert!(!can_reserve(u64::MAX));
    }

    #[test]
    fn reader_busy_eviction_tamper_and_crash() {
        let tmp = env::temp_dir().join(format!("core-pool-{}", std::process::id()));
        fs::create_dir(&tmp).unwrap();
        #[cfg(unix)]
        let tmp = tmp.canonicalize().unwrap();
        let open = || Pool::open(&tmp, &tmp.join("repo"), &tmp.join("target")).unwrap();
        let key = |i| format!("{}{:064x}", "1".repeat(64), i);
        let data = || Some(b"published".to_vec());
        let a = key(1);
        let b = key(2);
        let c = key(3);
        let pool = open();
        assert!(!pool.obtain(&a, data).unwrap().1);
        drop(pool);
        let reader = open();
        assert!(open().obtain(&a, || panic!("must be a hit")).unwrap().1);
        assert!(open().obtain(&b, || panic!("lease held")).is_none());
        drop(reader);
        for i in 2..=11 {
            assert!(!open().obtain(&key(i), data).unwrap().1);
            assert_eq!(open().inventory().unwrap().1.len(), 2);
        }
        let p = open();
        assert!(!p.data.join(&a).exists());
        let path = p.data.join(&c);
        let mut partial = os::open(&path, true).unwrap();
        let id = os::record(&partial, false).unwrap();
        let record = format!("{MARKER} {c} {id} 500 {}", digest("new"));
        drop(create(&p.pins.join("pending"), record.as_bytes()).unwrap());
        partial.write_all(b"unfinished").unwrap();
        drop(partial);
        drop(p);
        let pool = open();
        assert!(!path.exists() && !pool.pins.join("pending").exists());
        let name = key(11);
        let blob = pool.data.join(&name);
        let other = tmp.join("other");
        fs::hard_link(&blob, &other).unwrap();
        assert!(pool.obtain(&name, data).is_none());
        assert_eq!(fs::read(&other).unwrap(), b"published");
        os::remove(&other).unwrap();
        os::remove(&blob).unwrap();
        drop(create(&blob, b"malicious").unwrap());
        assert!(pool.obtain(&name, data).is_none());
        drop(pool);
        let p = open();
        let unknown = p.data.join("foreign");
        fs::write(&unknown, b"keep").unwrap();
        assert!(p.obtain(&b, data).is_none());
        assert_eq!(fs::read(unknown).unwrap(), b"keep");
        assert!(Pool::open(&tmp, &tmp, &tmp.join("target")).is_none());
        drop(p);
        for name in [".core-s-material-v1", ".core-s-pins-v1"] {
            for f in fs::read_dir(tmp.join(name)).unwrap() {
                os::remove(&f.unwrap().path()).unwrap();
            }
        }
        fs::remove_dir_all(tmp).unwrap();
    }
}
