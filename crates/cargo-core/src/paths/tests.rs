use super::*;
use std::fs;

#[test]
fn links_to_identical_content_do_not_move_a_source_into_scope() {
    let base = std::env::temp_dir().join(format!("core-path-{}", std::process::id()));
    fs::create_dir(&base).unwrap();
    let dir = base.join("other");
    fs::create_dir(&dir).unwrap();
    let src = base.join("lib.rs");
    let other = dir.join("lib.rs");
    fs::write(&src, b"").unwrap();
    fs::hard_link(&src, &other).unwrap();
    assert!(source(src.to_str(), &src));
    assert!(!source(None, &src));
    assert!(!source(other.to_str(), &src));
    assert!(!same_dir(&dir, &base));
    assert!(!inside(&src, &dir));
    assert_eq!(relative(&src, &dir), None);
    #[cfg(unix)]
    {
        let link = base.join("redirect");
        std::os::unix::fs::symlink(&dir, &link).unwrap();
        assert!(!same_dir(&link, &dir));
        assert!(!source(link.join("lib.rs").to_str(), &other));
    }
    fs::remove_dir_all(base).unwrap();
}

#[cfg(target_os = "macos")]
#[test]
fn system_temporary_alias_preserves_scope_in_both_directions() {
    let a = Path::new("/var/tmp");
    let b = Path::new("/private/var/tmp");
    assert!(same_dir(a, b) && same_dir(b, a));
    assert_eq!(
        relative(&a.join("project/src/lib.rs"), b),
        Some(Path::new("project/src/lib.rs"))
    );
    assert!(inside(&b.join("subdir"), a));
    assert!(inside(&a.join("subdir"), b));
    assert_eq!(relative(&a.join("../other"), b), None);
    assert!(!same_dir(a, Path::new("/private/tmp")));
}
