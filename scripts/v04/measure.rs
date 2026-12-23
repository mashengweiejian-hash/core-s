//! Disposable test copy only. Inputs are a per-run private fixture and an
//! out-of-band digest supplied by its owner. No hook in the distributed CLI.
use std::fs;
use std::path::Path;
use std::time::Instant;

pub fn stamp(start: Instant, stage: &str) {
    eprintln!("M1 {} {}", stage, start.elapsed().as_micros());
}

pub fn hydrate(to: &Path) {
    let Some(pin) = std::env::var_os("M1_PIN") else {
        return;
    };
    let home = std::env::var_os("M1_SOURCE").unwrap();
    let raw = fs::read(Path::new(&home).join("inventory")).unwrap();
    assert_eq!(core_engine::digest(&raw), pin.to_str().unwrap());
    let files: Vec<(u64, String, String, bool)> = serde_json::from_slice(&raw).unwrap();
    for (_, rel, expected, exe) in files {
        assert!(rel.starts_with("debug/") && !rel.contains("..") && !rel.contains('\\'));
        let p = Path::new(&home).join("pool").join(&rel);
        let q = to.join(rel);
        assert!(core_engine::source_path(&p) && p.is_file() && !q.exists());
        let bytes = fs::read(p).unwrap();
        assert_eq!(core_engine::digest(&bytes), expected);
        fs::create_dir_all(q.parent().unwrap()).unwrap();
        fs::write(&q, bytes).unwrap();
        assert_eq!(core_engine::digest(fs::read(&q).unwrap()), expected);
        #[cfg(unix)]
        if exe {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&q, fs::Permissions::from_mode(0o700)).unwrap();
        }
        #[cfg(windows)]
        let _ = exe;
    }
}
