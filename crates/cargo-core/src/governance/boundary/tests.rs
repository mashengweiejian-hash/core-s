use super::*;

fn attempt(
    src: &Path,
    cargo_src: &Path,
    file: &Path,
    hash: &str,
) -> std::result::Result<(), &'static str> {
    fs::write(
        src,
        format!(
            r#"
        #[link(name={file:?}, kind="static", modifiers="+verbatim")]
        unsafe extern "C" {{ fn value(x:u32)->u32; }}
        pub fn quote(x:u32)->u32 {{ unsafe {{ value(x) }} }}"#
        ),
    )
    .unwrap();
    let pkg = json!({"name":"rates","version":"1","dependencies":[],
                   "targets":[{"kind":["lib"],"src_path":cargo_src}]});
    let d = External {
        package: &pkg,
        src: src.into(),
        hash: String::new(),
        features: &Value::Null,
    };
    let r = json!({
        "id":"fee","owner":"operator","review":"local","reason":"test","target":"host",
        "version":"1","package":"rates","package_version":"1","kind":"ffi","source":"path",
        "path":"quote","signature":"fn(u32)->u32","expires":2,"roots":["root"],"writes":[],
        "no_alloc":true,"no_panic":true,"min":0,"max":10,"result_min":0,"result_max":10,
        "library":file,"library_sha256":hash,"abi":"C","link_name":"value","no_callback":true,
        "no_unwind":true,"memory":"scalar-only","resolution":"static-verbatim"
    });
    let grant = json!({"digest":"approved","expires":2,"roots":["root"]});
    let mut end = u64::MAX;
    validate(&r, Some(&d), &grant, 1, &mut end, "approved")
}

#[test]
fn library_and_source_aliases_are_independent_of_the_grant_checks() {
    let name = format!("cores-ffi-{}", std::process::id());
    let root = Path::new("/private/var/tmp").join(&name);
    let alias = Path::new("/var/tmp").join(name);
    fs::create_dir(&root).unwrap();
    fs::create_dir(root.join("src")).unwrap();
    let src = root.join("src/lib.rs");
    let alt_src = alias.join("src/lib.rs");
    let library = root.join("a.a");
    fs::write(&library, b"contents").unwrap();
    let hash = digest(b"contents");
    assert_eq!(attempt(&src, &src, &alias.join("a.a"), &hash), Ok(()));
    assert_eq!(attempt(&src, &alt_src, &library, &hash), Ok(()));
    assert_eq!(crate::paths::anchor(&alt_src, &root), src);
    let other = root.join("other");
    fs::create_dir(&other).unwrap();
    fs::hard_link(&library, other.join("a.a")).unwrap();
    fs::hard_link(&src, other.join("lib.rs")).unwrap();
    std::os::unix::fs::symlink(&library, root.join("link.a")).unwrap();
    for invalid in [
        other.join("a.a"),
        root.join("link.a"),
        alias.join("link.a"),
        root.join("src/../a.a"),
    ] {
        assert_eq!(attempt(&src, &alt_src, &invalid, &hash), Err("FFI_LIBRARY"));
    }
    assert_eq!(attempt(&src, &src, &library, "wrong"), Err("FFI_LIBRARY"));
    assert_eq!(
        attempt(&src, &other.join("lib.rs"), &library, &hash),
        Err("BOUNDARY_IDENTITY")
    );
    fs::remove_dir_all(root).unwrap();
}
