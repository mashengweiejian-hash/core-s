// All simulated compiler inputs live under our unique temporary directory.
use super::*;
const ARM: &str = "aarch64-unknown-none";
const X86: &str = "x86_64-unknown-none";
const CFG: &str = "target_arch=\"aarch64\"\ntarget_pointer_width=\"64\"\ntarget_endian=\"little\"\ntarget_os=\"none\"\npanic=\"abort\"";

struct Scratch(PathBuf);
impl Scratch {
    fn new(test: &str) -> Self {
        let root = env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("core-g1-{test}-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        Self(root)
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn component_and_cfg_are_required_and_content_bound() {
    let root = Scratch::new("component");
    let dir = root.0.join("lib").join("rustlib").join(ARM).join("lib");
    let probe = |t: &str, cfg: &str, release: &str| {
        platform(
            t,
            release,
            cfg,
            root.0.to_str().unwrap(),
            dir.to_str().unwrap(),
            &mut Pins::new(),
        )
    };
    let get = || probe(ARM, CFG, "release: 1.99.1");
    assert!(matches!(get(), Err(Blocked("TARGET_COMPONENT_MISSING"))));
    fs::create_dir_all(&dir).unwrap();
    for lib in ["core", "alloc", "compiler_builtins"] {
        assert!(matches!(get(), Err(Blocked("TARGET_COMPONENT_MISSING"))));
        fs::write(dir.join(format!("lib{lib}-fedc.rlib")), b"original").unwrap();
    }
    let original = get().ok().unwrap();
    for (key, val) in [
        ("aarch64", "x86_64"),
        ("width=\"64\"", "width=\"32\""),
        ("little", "big"),
        ("abort", "unwind"),
        ("none", "linux"),
    ] {
        assert!(probe(ARM, &CFG.replace(key, val), "release: 1.99.1").is_err());
    }
    assert!(probe(ARM, &format!("{CFG}\npanic=\"unwind\""), "release: 1.99.1").is_err());
    assert!(probe(ARM, CFG, "release: 1.99.1-nightly").is_err());
    assert_ne!(
        probe(
            ARM,
            &format!("{CFG}\ntarget_feature=\"neon\""),
            "release: 1.99.1"
        )
        .ok()
        .unwrap(),
        original
    );
    assert!(probe(X86, &CFG.replace("aarch64", "x86_64"), "release: 1.99.1").is_err());
    let path = dir.join("libcore-fedc.rlib");
    let mtime = path.metadata().unwrap().modified().unwrap();
    fs::write(&path, b"modified").unwrap();
    fs::File::options()
        .write(true)
        .open(&path)
        .unwrap()
        .set_modified(mtime)
        .unwrap();
    assert_eq!(path.metadata().unwrap().modified().unwrap(), mtime);
    assert_ne!(get().ok().unwrap()["libraries"], original["libraries"]);
    fs::write(&path, b"original").unwrap();
    assert_eq!(get().ok().unwrap(), original);
}

#[test]
fn wrong_profile_role_architecture_and_duplicate_artifacts_fail_closed() {
    let root = Scratch::new("artifact");
    let manifest_path = root.0.join("Cargo.toml");
    fs::write(&manifest_path, b"[profile.dev]\noverflow-checks=false\n").unwrap();
    assert!(manifest(&root.0).is_err());
    fs::write(
        &manifest_path,
        b"[profile.dev]\noverflow-checks=true\npanic='abort'\n",
    )
    .unwrap();
    let src = root.0.join("lib.rs");
    fs::write(&src, b"#![no_std]\n").unwrap();
    let target = root.0.join("target");
    let unit = json!({"name":"meter","kind":["lib"],"edition":"2021","src_path":src});
    let data = json!({"workspace_root":root.0,"target_directory":target,"workspace_members":["app"],
        "packages":[{"id":"app","manifest_path":manifest_path,"name":"meter","targets":[unit]}],
        "resolve":{"nodes":[{"id":"app","deps":[],"features":[]}]}});
    let o = Options {
        rules: Rules::V08,
        target: Some(ARM.into()),
        ..Options::default()
    };
    let mut p = Project::load(&data, &o).ok().unwrap();
    p.roles
        .host
        .insert("sdk".into(), ("meter".into(), src.clone(), "lib".into()));
    let event = |id: &str, t: &str, file: &str| {
        let base = target.join(t).join("debug").join("deps");
        fs::create_dir_all(&base).unwrap();
        let path = base.join(file);
        fs::write(&path, b"unit").unwrap();
        json!({"package_id":id,"target":unit,"filenames":[path]})
    };
    let mut seen = BTreeSet::new();
    let a = event("app", ARM, "libmeter-abcd.rmeta");
    let b = event("sdk", "", "libmeter-abcd.rlib");
    let mut wrong = a.clone();
    wrong["target"]["kind"] = json!(["proc-macro"]);
    for invalid in [
        event("app", "", "libmeter-abcd.rmeta"),
        event("sdk", ARM, "libmeter-abcd.rlib"),
        event("app", X86, "libmeter-abcd.rmeta"),
        event("app", ARM, "libother-abcd.rmeta"),
        event("bad", ARM, "libmeter-abcd.rmeta"),
        wrong,
    ] {
        assert!(artifact(&p, ARM, &invalid, &mut seen).is_err());
        assert!(seen.is_empty());
    }
    for valid in [a, b] {
        assert!(artifact(&p, ARM, &valid, &mut seen).is_ok());
        assert!(artifact(&p, ARM, &valid, &mut seen).is_err());
    }
    assert!(complete(&p, &seen).is_ok());
    assert!(complete(&p, &BTreeSet::new()).is_err());
    p.units.get_mut("app").unwrap().contract_macro = true;
    for name in ["core_contracts", "core_spec"] {
        p.roles
            .host
            .insert(name.into(), (name.into(), src.clone(), "lib".into()));
        assert!(matches!(
            complete(&p, &seen),
            Err(Blocked("MISSING_HOST_ARTIFACT"))
        ));
        seen.insert(name.into());
    }
    assert!(complete(&p, &seen).is_ok());
    seen.remove("sdk");
    assert!(matches!(
        complete(&p, &seen),
        Err(Blocked("MISSING_HOST_ARTIFACT"))
    ));
}

#[test]
fn arm_components_are_not_interchangeable() {
    let root = Scratch::new("abi");
    let soft = "aarch64-unknown-none-softfloat";
    for (triple, abi, other) in [(ARM, "", soft), (soft, "softfloat", ARM)] {
        let base = root.0.join("lib/rustlib");
        let rel = format!("lib/rustlib/{triple}/lib/libcore-feed.rlib");
        let mut pins = Pins::new();
        pins.insert(root.0.join(&rel), digest("core"));
        fs::create_dir_all(&base).unwrap();
        let manifest = base.join(format!("manifest-rust-std-{triple}"));
        let facts = format!("{CFG}\ntarget_abi=\"{abi}\"");
        let sysroot = root.0.to_str().unwrap();
        fs::write(&manifest, format!("file:{}", rel.replace(triple, other))).unwrap();
        assert!(crate::stable::component(triple, sysroot, &facts, &mut pins).is_err());
        let mut foreign = Pins::new();
        foreign.insert(root.0.join(rel.replace(triple, other)), digest("other"));
        assert!(crate::stable::component(triple, sysroot, &facts, &mut foreign).is_err());
        fs::write(&manifest, format!("file:{rel}")).unwrap();
        let wrong_abi = if abi.is_empty() { "softfloat" } else { "" };
        let wrong = format!("{CFG}\ntarget_abi=\"{wrong_abi}\"");
        assert!(crate::stable::component(triple, sysroot, &wrong, &mut pins).is_err());
        assert!(crate::stable::component(triple, sysroot, &facts, &mut pins).is_ok());
    }
}
