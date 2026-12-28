use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    process::Command,
    sync::atomic::{AtomicUsize, Ordering},
    time::SystemTime,
};

const PACKAGE:&str="[package]\r\nname='sample'\r\nedition='2021'\r\nversion='1.0.0'\r\n[dependencies]\r\n# preserve this";
const SOURCE: &str = "pub fn inspect(n: u32) -> u32 { n }";
static NEXT: AtomicUsize = AtomicUsize::new(0);
struct Repo(PathBuf, PathBuf);
impl Drop for Repo {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.1).unwrap();
    }
}
fn sdk() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../core-contracts")
        .canonicalize()
        .unwrap()
}
fn repo() -> Repo {
    let p = std::env::temp_dir().join(format!(
        "core 初 {} {}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&p).unwrap();
    // A real local kit: temporary project and reviewed pair are siblings.
    // The runner's system temp and checkout need not share a volume.
    let root = p.canonicalize().unwrap();
    for pkg in ["core-contracts", "core-spec"] {
        let dir = root.join(pkg);
        fs::create_dir_all(dir.join("src")).unwrap();
        for f in ["Cargo.toml", "src/lib.rs"] {
            fs::copy(sdk().parent().unwrap().join(pkg).join(f), dir.join(f)).unwrap();
        }
    }
    let p = root.join("consumer");
    fs::create_dir_all(p.join("src")).unwrap();
    fs::write(p.join("Cargo.toml"), PACKAGE).unwrap();
    fs::write(p.join("src/lib.rs"), SOURCE).unwrap();
    Repo(p, root)
}
fn snap(dir: &Path) -> BTreeMap<PathBuf, (SystemTime, Vec<u8>)> {
    let mut out = BTreeMap::new();
    for entry in fs::read_dir(dir).unwrap() {
        let p = entry.unwrap().path();
        let body = if p.is_dir() {
            out.extend(snap(&p));
            vec![]
        } else {
            fs::read(&p).unwrap()
        };
        out.insert(p.clone(), (p.metadata().unwrap().modified().unwrap(), body));
    }
    out
}
impl Repo {
    fn cli(&self) -> Command {
        let mut c = Command::new(env!("CARGO_BIN_EXE_cargo-core"));
        c.current_dir(&self.0).arg("core");
        c
    }
    fn run(&self, cmd: &str, opts: &[&str], rc: i32) -> Value {
        let o = self
            .cli()
            .args([
                cmd,
                "--json",
                "--sdk",
                self.1.join("core-contracts").to_str().unwrap(),
            ])
            .args(opts)
            .output()
            .unwrap();
        assert_eq!(o.status.code(), Some(rc), "{o:?}");
        let v: Value = serde_json::from_slice(&o.stdout).unwrap();
        assert_eq!(v["schema"], "core.agent.v3");
        assert_eq!(v["exit_code"], rc);
        assert_eq!(v["certified"], 0);
        assert_eq!(v["executed"], false);
        v
    }
}

#[test]
fn no_build_no_config_execution_no_writes() {
    let r = repo();
    fs::write(
        r.0.join("build.rs"),
        r#"fn main(){std::fs::write("ran","no").unwrap()}"#,
    )
    .unwrap();
    fs::create_dir(r.0.join(".cargo")).unwrap();
    fs::write(
        r.0.join(".cargo/config.toml"),
        "[build]\nrustc-wrapper = 'never-run'",
    )
    .unwrap();
    let before = snap(&r.0);
    let info = r.run("doctor", &["--schema", "core.agent.v3"], 0);
    assert_eq!(info["build"]["build_script"], true);
    for b in [
        "NO_ROOTS",
        "UNAPPROVED_BUILD",
        "UNVERIFIED_COMPILER_CONFIG",
        "SDK_NOT_CONFIGURED",
    ] {
        assert!(info["blockers"].as_array().unwrap().iter().any(|v| v == b));
    }
    assert_eq!(info["candidates"], 1);
    assert_eq!(info["recommendation"]["symbol"], "sample::inspect");
    let preview = r.run("init", &[], 0);
    assert_eq!(preview["status"], "PREVIEW");
    assert!(!preview["patch"].as_str().unwrap().contains("trust"));
    let term = r
        .cli()
        .args(["doctor", "--rules", "v0.5"])
        .output()
        .unwrap();
    assert!(term.status.success());
    assert!(String::from_utf8(term.stdout)
        .unwrap()
        .contains("0 certified"));
    assert_eq!(snap(&r.0), before);
}

#[test]
fn exact_addition_idempotent_and_preview_bound() {
    let r = repo();
    let p = r.0.join("Cargo.toml");
    let before = snap(&r.0);
    let first = r.run("init", &[], 0);
    assert_eq!(first, r.run("init", &["--manifest-path", "Cargo.toml"], 0));
    let token = first["plan_sha256"].as_str().unwrap();
    assert!(first["patch"]
        .as_str()
        .unwrap()
        .contains("path = \"../core-contracts\""));
    fs::write(&p, format!("{PACKAGE}\r\n# edit")).unwrap();
    let changed = snap(&r.0);
    assert_eq!(
        r.run("init", &["--apply", "--expect", token], 2)["blockers"][0],
        "STALE_PLAN"
    );
    assert_eq!(snap(&r.0), changed);
    fs::write(&p, PACKAGE).unwrap();
    let result = r.run("init", &["--apply", "--expect", token], 0);
    assert_eq!(result["status"], "APPLIED");
    let body = fs::read_to_string(&p).unwrap();
    assert_eq!(
        body,
        format!("{PACKAGE}{}", first["patch"].as_str().unwrap())
    );
    assert!(!body.replace("\r\n", "").contains('\n'));
    let mut after = snap(&r.0);
    assert_eq!(r.run("init", &["--apply"], 0)["status"], "UNCHANGED");
    assert_eq!(r.run("init", &[], 0)["patch"], "");
    assert_eq!(r.run("doctor", &[], 0)["sdk"]["configured"], true);
    assert_eq!(after, snap(&r.0));
    after.insert(p.clone(), before[&p].clone());
    assert_eq!(after, before);
}

#[test]
fn sibling_kit_is_portable_after_moving_the_entire_tree() {
    let mut r = repo();
    let before = snap(&r.1);
    r.run("doctor", &[], 0);
    let plan = r.run("init", &[], 0);
    assert_eq!(before, snap(&r.1));
    let patch = plan["patch"].as_str().unwrap();
    assert_eq!(patch.lines().last(), Some(r#"path = "../core-contracts""#));
    assert_eq!(r.run("init", &["--apply"], 0)["status"], "APPLIED");
    let manifest = fs::read(r.0.join("Cargo.toml")).unwrap();
    let dest = r.1.with_file_name(format!(
        "moved kit {}",
        r.1.file_name().unwrap().to_str().unwrap()
    ));
    fs::rename(&r.1, &dest).unwrap();
    r.1 = dest;
    r.0 = r.1.join("consumer");
    let moved = snap(&r.1);
    assert_eq!(fs::read(r.0.join("Cargo.toml")).unwrap(), manifest);
    assert_eq!(r.run("doctor", &[], 0)["sdk"]["configured"], true);
    assert_eq!(r.run("init", &[], 0)["patch"], "");
    assert_eq!(r.run("init", &["--apply"], 0)["status"], "UNCHANGED");
    assert_eq!(moved, snap(&r.1));
}

#[test]
fn matching_sdk_contents_in_another_directory_do_not_rebind() {
    let r = repo();
    let other = repo();
    r.run("init", &["--apply"], 0);
    let before = snap(&r.1);
    let out = r
        .cli()
        .args(["init", "--apply", "--rules", "v0.5", "--json", "--sdk"])
        .arg(other.1.join("core-contracts"))
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    let doc: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(doc["sdk"]["error"], "SDK_CONFLICT");
    assert_eq!(snap(&r.1), before);
}

#[cfg(target_os = "macos")]
#[test]
fn sdk_via_both_macos_directory_spellings_has_one_plan() {
    let r = repo();
    // The SDK can be supplied through the caller's temp path or through
    // the child's cwd. Mounted APFS volumes can preserve both spellings.
    let before = snap(&r.1);
    let out = r
        .cli()
        .args([
            "init",
            "--rules",
            "v0.8",
            "--json",
            "--sdk",
            "../core-contracts",
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    let local: Value = serde_json::from_slice(&out.stdout).unwrap();
    let absolute = r.run("init", &[], 0);
    assert_eq!(local, absolute);
    assert_eq!(
        absolute["patch"].as_str().unwrap().lines().last(),
        Some(r#"path = "../core-contracts""#)
    );
    assert_eq!(before, snap(&r.1));
}

#[test]
fn fail_closed_on_conflicts_and_read_only() {
    let r = repo();
    let p = r.0.join("Cargo.toml");
    for edit in [
        "core-contracts='1'",
        "another={package='core-contracts', path='../other'}",
        "[target.'cfg(unix)'.dependencies]\ncore_contracts='0.1'",
        "[patch.crates-io]\ncore-spec={path='custom'}",
        "[dev-dependencies]\ncore-contracts='1'",
        "malformed",
    ] {
        fs::write(&p, format!("{PACKAGE}\n{edit}")).unwrap();
        let before = snap(&r.0);
        r.run("init", &["--apply"], 2);
        assert_eq!(snap(&r.0), before);
    }
    fs::write(&p, PACKAGE).unwrap();
    let original = p.metadata().unwrap().permissions();
    let mut ro = original.clone();
    ro.set_readonly(true);
    fs::set_permissions(&p, ro).unwrap();
    let result = r.run("init", &["--apply"], 2);
    fs::set_permissions(&p, original).unwrap();
    assert_eq!(result["blockers"][0], "READ_ONLY_OR_ALIAS");
    assert_eq!(fs::read_to_string(p).unwrap(), PACKAGE);
    fs::write(r.0.join(".core-init.pending"), "not ours").unwrap();
    let before = snap(&r.0);
    r.run("init", &["--apply"], 2);
    assert_eq!(snap(&r.0), before);
}

#[test]
fn version_and_command_scoping() {
    let r = repo();
    let before = snap(&r.0);
    for args in [
        &["init", "--apply", "--rules", "v0.4"][..],
        &["doctor", "--rules", "v0.4", "--schema", "core.agent.v3"],
        &[
            "init",
            "--apply",
            "--rules",
            "v0.5",
            "--schema",
            "core.agent.v2",
        ],
        &["doctor", "--rules", "v0.5", "--apply"],
        &["check", "--rules", "v0.5", "--apply"],
        &["init", "--rules", "v0.5", "--advisory"],
        &["init", "--rules", "v0.5", "--expect", "x"],
    ] {
        assert_eq!(
            r.cli()
                .args(args)
                .arg("--json")
                .output()
                .unwrap()
                .status
                .code(),
            Some(3)
        );
    }
    assert_eq!(snap(&r.0), before);
}

#[test]
fn source_obstacles_are_hints_even_on_annotated_roots() {
    let r = repo();
    fs::write(
        r.0.join("src/lib.rs"),
        r#"
struct Heap { s: String }
#[core_contracts::contract(no_panic)]
fn take(_s: Heap) {}
pub const fn frozen() {}
pub fn plain() {}
"#,
    )
    .unwrap();
    let v = r.run("doctor", &["--rules", "v0.5"], 0);
    assert_eq!(v["annotated"], 1);
    assert_eq!(v["candidates"], 1);
    assert_eq!(v["recommendation"]["symbol"], "sample::plain");
    assert!(v["blockers"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r == "UNPROVEN_HEAP_DROP"));

    // v0.6 recognizes the const function and the standard String destructor.
    let current = r.run("doctor", &[], 0);
    assert_eq!(current, r.run("doctor", &["--rules", "v0.8"], 0));
    assert_eq!(current["annotated"], 1);
    assert_eq!(current["candidates"], 2);
    assert_eq!(current["recommendation"]["symbol"], "sample::frozen");
    assert!(!current["blockers"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r == "UNPROVEN_HEAP_DROP"));
}

#[test]
fn member_only_and_no_policy_changes() {
    let r = repo();
    let p = r.0.join("Cargo.toml");
    let ws = "[workspace]\nmembers=['lib']\n[workspace.metadata.core]\ntrusted_boundary=[]\n";
    fs::write(&p, ws).unwrap();
    let child = r.0.join("lib");
    fs::create_dir(&child).unwrap();
    fs::rename(r.0.join("src"), child.join("src")).unwrap();
    fs::write(child.join("Cargo.toml"), PACKAGE).unwrap();
    let before = snap(&r.0);
    assert_eq!(r.run("doctor", &[], 0)["members"][0]["candidates"], 1);
    r.run("init", &["--apply"], 2);
    assert_eq!(snap(&r.0), before);
    r.run("init", &["--manifest-path", "lib/Cargo.toml", "--apply"], 0);
    assert_eq!(fs::read_to_string(p).unwrap(), ws);
    assert_eq!(
        fs::read_to_string(child.join("src/lib.rs")).unwrap(),
        SOURCE
    );
}

#[test]
fn sdk_must_match_both_reviewed_sources() {
    let r = repo();
    for pkg in ["core-contracts", "core-spec"] {
        let d = r.0.join(pkg);
        fs::create_dir_all(d.join("src")).unwrap();
        for f in ["Cargo.toml", "src/lib.rs"] {
            fs::copy(sdk().parent().unwrap().join(pkg).join(f), d.join(f)).unwrap();
        }
    }
    fs::write(r.0.join("core-spec/src/lib.rs"), "").unwrap();
    let before = snap(&r.0);
    let out = r
        .cli()
        .args([
            "init",
            "--rules",
            "v0.5",
            "--apply",
            "--sdk",
            "core-contracts",
            "--json",
        ])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    assert!(String::from_utf8(out.stdout)
        .unwrap()
        .contains("SDK_PAIR_MISMATCH"));
    assert_eq!(snap(&r.0), before);
}
#[cfg(unix)]
#[test]
fn manifest_aliases_are_never_replaced() {
    let r = repo();
    let p = r.0.join("Cargo.toml");
    let other = r.0.join("other");
    fs::rename(&p, &other).unwrap();
    std::os::unix::fs::symlink(&other, &p).unwrap();
    r.run("init", &["--apply"], 2);
    assert!(p.is_symlink());
    fs::remove_file(&p).unwrap();
    fs::hard_link(&other, &p).unwrap();
    r.run("init", &["--apply"], 2);
    assert_eq!(fs::read_to_string(other).unwrap(), PACKAGE);
}

#[test]
fn local_proc_macros_and_toolchain_are_inventory_only() {
    let r = repo();
    fs::write(
        r.0.join("rust-toolchain.toml"),
        "[toolchain]\nchannel='1.95.0'\n",
    )
    .unwrap();
    fs::write(
        r.0.join("Cargo.toml"),
        format!("{PACKAGE}\nderive_here={{ path='derive' }}\n"),
    )
    .unwrap();
    let d = r.0.join("derive");
    fs::create_dir(&d).unwrap();
    fs::write(
        d.join("Cargo.toml"),
        format!("{PACKAGE}\n[lib]\nproc-macro=true\n"),
    )
    .unwrap();
    let before = snap(&r.0);
    let row = r.run("doctor", &[], 0);
    assert_eq!(row["toolchain"]["pinned"], "1.95.0");
    assert_eq!(row["toolchain"]["probed"], false);
    assert_eq!(row["build"]["executable_dependencies"][0], "derive_here");
    assert!(row["blockers"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r == "UNAPPROVED_BUILD"));
    assert_eq!(snap(&r.0), before);
}

#[test]
fn default_inherits_the_prior_sdk_and_survey_but_not_plan_authority() {
    let r = repo();
    let before = snap(&r.1);
    let previous = r.run("init", &["--rules", "v0.5"], 0);
    let current = r.run("init", &[], 0);
    let prior = r.run("init", &["--rules", "v0.6"], 0);
    assert_eq!(current, r.run("init", &["--rules", "v0.8"], 0));
    assert_eq!(prior["rules"], "v0.6");
    assert_eq!(current["rules"], "v0.8");
    assert_eq!(current["patch"], previous["patch"]);
    assert_eq!(current["recommendation"], previous["recommendation"]);
    let doctor = r.run("doctor", &["--rules", "v0.6"], 0);
    assert_eq!(doctor["rules"], "v0.6");
    assert_eq!(doctor["inventory"], previous["inventory"]);
    let v5 = previous["plan_sha256"].as_str().unwrap();
    let v8 = current["plan_sha256"].as_str().unwrap();
    let v6 = prior["plan_sha256"].as_str().unwrap();
    assert_ne!(v5, v6);
    assert_ne!(v6, v8);
    for (version, token) in [("v0.5", v6), ("v0.6", v5), ("v0.8", v6), ("v0.6", v8)] {
        let stale = r.run(
            "init",
            &["--rules", version, "--apply", "--expect", token],
            2,
        );
        assert_eq!(stale["blockers"][0], "STALE_PLAN");
    }
    assert_eq!(snap(&r.1), before);
    let applied = r.run("init", &["--rules", "v0.6", "--apply", "--expect", v6], 0);
    assert_eq!(applied["status"], "APPLIED");
    assert_eq!(r.run("init", &["--apply"], 0)["status"], "UNCHANGED");
}

#[test]
fn invalid_diff_still_names_the_negotiated_rule() {
    let r = repo();
    for rule in ["v0.5", "v0.6", "v0.8"] {
        let out = r
            .cli()
            .args(["diff", "--rules", rule, "--json"])
            .output()
            .unwrap();
        assert_eq!(out.status.code(), Some(3));
        let doc: Value = serde_json::from_slice(&out.stdout).unwrap();
        assert_eq!(doc["rules"], rule);
        assert_eq!(doc["incomplete"][0], "DIFF_ARGUMENT");
    }
}
