//! Offline public L1 evidence. Cargo binding, adapters and platform behavior are separate gates.
use core_engine::{Analysis, Report, Rules, Unit};
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

const BINDINGS: [&str; 4] = ["concrete", "qualified", "shadowing", "impl-set"];
const DESTRUCTION: [&str; 4] = ["moves", "overwrite", "exits", "drop"];
const CONTAINERS: [&str; 4] = ["capacity", "utf8", "elements", "aliases"];
const ITERATORS: [&str; 4] = ["lazy", "search", "reduce", "residual"];
const EXTENSIONS: [&str; 6] = [
    "float",
    "const-bits",
    "copy-tuple",
    "dimensions",
    "conversion",
    "reductions",
];
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Suite {
    unit: String,
    contract_macro: bool,
    features: BTreeSet<String>,
    dependencies: BTreeMap<String, String>,
    #[serde(rename = "rules")]
    _archived_labels: Vec<String>,
    cases: Vec<String>,
}

#[derive(Deserialize, Debug)]
struct Expected {
    id: String,
    root: String,
    status: String,
    exit: u8,
    #[serde(default)]
    blocked_module: Option<String>,
    diagnostics: Vec<Diagnostic>,
}

#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
struct Diagnostic {
    code: String,
    reason: String,
    path_prefix: Vec<String>,
}

fn load<T: DeserializeOwned>(path: &Path) -> T {
    let data = fs::read(path)
        .unwrap_or_else(|e| panic!("{}: {e}", path.display().to_string().replace('\\', "/")));
    serde_json::from_slice(&data)
        .unwrap_or_else(|e| panic!("{}: {e}", path.display().to_string().replace('\\', "/")))
}

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .canonicalize()
        .unwrap()
}

fn directories(dir: &Path) -> Vec<String> {
    fs::read_dir(dir)
        .unwrap()
        .map(Result::unwrap)
        .filter(|e| {
            let ty = e.file_type().unwrap();
            assert!(!ty.is_symlink(), "linked fixture: {:?}", e.path());
            ty.is_dir()
        })
        .map(|e| e.file_name().into_string().unwrap())
        .collect()
}

impl Suite {
    fn read(dir: &Path) -> Self {
        let mut suite: Self = load(&dir.join("manifest.json"));
        suite.cases.sort();
        for pair in suite.cases.windows(2) {
            assert_ne!(pair[0], pair[1], "duplicate ID: {}", pair[0]);
        }
        // The directory inventory audits completeness. Only the manifest schedules runs.
        let mut found = Vec::new();
        for group in directories(dir) {
            for case in directories(&dir.join(&group)) {
                found.push(format!("{group}/{case}"));
            }
        }
        found.sort();
        assert_eq!(suite.cases, found, "missing or unlisted fixture");
        suite
    }

    fn evaluate(&self, dir: &Path, rules: Rules, prior: &Value) -> (Analysis, u8, Value) {
        let src = dir.join("input.rs");
        let unit = Unit {
            name: self.unit.clone(),
            src: src.clone(),
            deps: self.dependencies.clone(),
            features: self.features.clone(),
            contract_macro: self.contract_macro,
        };
        let data = fs::read(&src).unwrap_or_else(|e| panic!("{}: {e}", src.display()));
        let sources = BTreeMap::from([(src, core_engine::digest(data))]);
        let mut report = Report::default();
        let analysis = core_engine::check(dir, vec![unit], &sources, prior, rules, &mut report);
        let (exit, doc) = report.finish("fixture");
        (analysis, exit, doc)
    }
}

fn matches(want: &Expected, analysis: &Analysis, exit: u8, doc: &Value) -> bool {
    let actual = doc["diagnostics"].as_array().unwrap();
    let indexed = !want.root.is_empty();
    let roots = indexed
        .then(|| want.root.clone())
        .into_iter()
        .collect::<BTreeSet<_>>();
    exit == want.exit
        && doc["status"] == want.status
        && doc["coverage"]["roots"] == roots.len() + usize::from(want.blocked_module.is_some())
        && analysis.root_ids == roots
        && (indexed || (exit == 2 && !actual.is_empty()))
        && actual.len() == want.diagnostics.len()
        && actual.iter().zip(&want.diagnostics).all(|(d, w)| {
            d["level"] == "L1"
                && d["symbol"] == *want.blocked_module.as_ref().unwrap_or(&want.root)
                && d["evidence"]
                    == if w.code == "UNKNOWN" {
                        "incomplete"
                    } else {
                        "static_path"
                    }
                && d["code"] == w.code
                && d["reason"] == w.reason
                && if indexed {
                    w.path_prefix.first() == Some(&want.root)
                } else {
                    w.path_prefix.is_empty() && d["path"] == json!([])
                }
                && d["path"].as_array().is_some_and(|path| {
                    path.len() >= w.path_prefix.len()
                        && path.iter().zip(&w.path_prefix).all(|(a, b)| a == b)
                })
        })
}

#[test]
fn raw_ledger_requires_the_same_rules() {
    let dir = fixtures();
    let suite = Suite::read(&dir);
    let case = dir.join("propagation/forward");
    for (a, b) in [(Rules::V08, Rules::V10), (Rules::V10, Rules::V08)] {
        let (prior, rc, _) = suite.evaluate(&case, a, &Value::Null);
        assert_eq!(rc, 0);
        let (cold, rc, _) = suite.evaluate(&case, b, &prior.database);
        assert_eq!(rc, 0);
        assert_eq!(cold.stats["reused"], json!({}));
        let (hot, rc, _) = suite.evaluate(&case, b, &cold.database);
        assert_eq!(rc, 0);
        assert_eq!(hot.stats["reused"]["sample::run"], "footprint");
    }
}

// Exercise the production test path against disposable copies, never against edited goldens.
struct CopyDir(PathBuf);

impl CopyDir {
    fn new(label: &str) -> Self {
        let base = std::env::temp_dir().canonicalize().unwrap();
        let path = base.join(format!("engine-{label}-{}", std::process::id()));
        fs::create_dir(&path).unwrap();
        let copy = Self(path);
        let src = fixtures();
        fs::copy(src.join("manifest.json"), copy.0.join("manifest.json")).unwrap();
        for case in Suite::read(&src).cases {
            fs::create_dir_all(copy.0.join(&case)).unwrap();
            for name in ["input.rs", "expected.json"] {
                fs::copy(src.join(&case).join(name), copy.0.join(&case).join(name)).unwrap();
            }
        }
        copy
    }
}

impl Drop for CopyDir {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
#[should_panic(expected = "duplicate ID")]
fn duplicate_id_fails() {
    let dir = CopyDir::new("duplicate");
    let path = dir.0.join("manifest.json");
    let mut manifest: Value = load(&path);
    let cases = manifest["cases"].as_array_mut().unwrap();
    cases.push(cases[0].clone());
    fs::write(path, manifest.to_string()).unwrap();
    Suite::read(&dir.0);
}

#[path = "bindings/cases.rs"]
mod bindings;

#[path = "destruction/cases.rs"]
mod destruction;

#[path = "contracts/g3.rs"]
mod containers;

#[path = "contracts/effects.rs"]
mod effects;
#[path = "contracts/g4.rs"]
mod iterators;

fn run_native(dir: &Path, stem: &str, source: String) {
    run_native_with(dir, stem, source, &[]);
}

fn run_native_with(dir: &Path, stem: &str, source: String, flags: &[&str]) {
    use std::process::Command;

    let input = dir.join(format!("{stem}.rs"));
    let exe = dir.join(format!("{stem}{}", std::env::consts::EXE_SUFFIX));
    fs::write(&input, source).unwrap();
    let rustc = std::env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
    let compiled = Command::new(rustc)
        .args(["--edition=2021", "--test"])
        .args(flags)
        .arg(input)
        .arg("-o")
        .arg(&exe)
        .output()
        .unwrap();
    assert!(
        compiled.status.success(),
        "{}",
        String::from_utf8_lossy(&compiled.stderr)
    );
    let tested = Command::new(exe).output().unwrap();
    assert!(
        tested.status.success(),
        "{}",
        String::from_utf8_lossy(&tested.stdout)
    );
}
