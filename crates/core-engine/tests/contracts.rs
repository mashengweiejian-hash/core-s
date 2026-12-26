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

const GROUPS: [&str; 7] = [
    "allocation",
    "arithmetic",
    "inventory",
    "control",
    "panic",
    "propagation",
    "resource",
];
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
const LINKS: &str = "../../crates/core-engine/tests/fixtures";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Suite {
    unit: String,
    contract_macro: bool,
    features: BTreeSet<String>,
    dependencies: BTreeMap<String, String>,
    rules: Vec<String>,
    cases: Vec<String>,
}

#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
struct Expected {
    id: String,
    root: String,
    #[serde(default, rename = "v0.5")]
    v05: Option<Box<Expected>>,
    #[serde(default, rename = "v0.6")]
    v06: Option<Box<Expected>>,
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
        assert_eq!(suite.rules, ["v0.4", "v0.5", "v0.6"]);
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

fn run(dir: &Path) -> Value {
    let suite = Suite::read(dir);
    let mut rows = Vec::new();
    let mut inherited = 0;
    let mut coverage = BTreeSet::new();
    for id in &suite.cases {
        let case = dir.join(id);
        let want: Expected = load(&case.join("expected.json"));
        assert_eq!(&want.id, id, "wrong expected.json in {id}");
        let (group, _) = id.split_once('/').unwrap();
        let legacy = GROUPS.contains(&group);
        assert!(
            legacy
                || BINDINGS.contains(&group)
                || DESTRUCTION.contains(&group)
                || CONTAINERS.contains(&group)
                || ITERATORS.contains(&group)
                || EXTENSIONS.contains(&group),
            "unknown fixture group {group}"
        );
        inherited += usize::from(legacy);
        for v in [&want.v05, &want.v06].into_iter().flatten() {
            assert!(legacy && v.v05.is_none() && v.v06.is_none());
            assert_eq!(&v.id, id);
        }
        let v05 = want.v05.as_deref().unwrap_or(&want);
        for version in &suite.rules {
            let want = match version.as_str() {
                "v0.6" => want.v06.as_deref().unwrap_or(v05),
                _ if !legacy => continue,
                "v0.5" => v05,
                _ => &want,
            };
            if !legacy || version != "v0.6" {
                coverage.insert((group, want.status.clone()));
            }
            let rules = Rules::parse(version).unwrap();
            assert_eq!(rules.name(), version);
            let (analysis, exit, doc) = suite.evaluate(&case, rules, &Value::Null);
            let ok = matches(want, &analysis, exit, &doc)
                && (legacy
                    || doc["diagnostics"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .zip(&want.diagnostics)
                        .all(|(actual, expected)| actual["path"] == json!(expected.path_prefix)));
            if !ok {
                eprintln!("{id} {version}: expected {want:?}, got exit={exit} {doc}");
            }
            let diagnostics: Vec<_> = doc["diagnostics"].as_array().unwrap().iter().map(|d|
                json!({"code":d["code"], "reason":d["reason"], "evidence":d["evidence"], "path":d["path"], "symbol":d["symbol"]})
            ).collect();
            rows.push(json!({
                "id":id, "rules":rules.name(), "roots":analysis.root_ids,
                "status":doc["status"], "exit":exit, "diagnostics":diagnostics,
                "matched":ok, "input":format!("{LINKS}/{id}/input.rs"),
                "expected":format!("{LINKS}/{id}/expected.json")
            }));
        }
    }
    for group in GROUPS
        .into_iter()
        .chain(BINDINGS)
        .chain(DESTRUCTION)
        .chain(CONTAINERS)
        .chain(ITERATORS)
        .chain(EXTENSIONS)
    {
        for status in ["PASS", "REJECT", "UNKNOWN"] {
            assert!(
                coverage.contains(&(group, status.into())),
                "missing {group} {status}"
            );
        }
    }
    assert_eq!(inherited, 36);
    let scheduled = inherited * 2 + suite.cases.len();
    assert_eq!(rows.len(), scheduled, "skipped case");
    let failed = rows.iter().filter(|r| r["matched"] != true).count();
    json!({"level":"engine L1", "manifest": format!("{LINKS}/manifest.json"),
        "cases":suite.cases.len(), "evaluations":rows.len(), "failed":failed,
        "skipped":scheduled - rows.len(), "rows":rows})
}

fn markdown(data: &Value) -> String {
    let mut text = format!(
        "# Core S · Engine L1 capability matrix\n\n\
         {} independent cases · {} rule evaluations · {} mismatches · {} skipped. \
         [Configuration]({}) · [JSON with paths](capabilities.json)\n\n\
         UNKNOWN means insufficient evidence. Match compares the observed result with a reviewed expectation. \
         No Cargo binding, platform, L2 or internal path counts are included.\n\n\
         | Input | Rules | Status | Diagnostic | Reason | Expected | Match |\n\
         |---|---|---|---|---|---|---|\n",
        data["cases"], data["evaluations"], data["failed"], data["skipped"], data["manifest"].as_str().unwrap());
    for row in data["rows"].as_array().unwrap() {
        let get = |key: &str| row[key].as_str().unwrap();
        let list = |key: &str| {
            row["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .map(|d| d[key].as_str().unwrap())
                .collect::<Vec<_>>()
                .join(", ")
        };
        text.push_str(&format!(
            "| [{}]({}) | {} | {} | {} | {} | [expected]({}) | {} |\n",
            get("id"),
            get("input"),
            get("rules"),
            get("status"),
            list("code"),
            list("reason"),
            get("expected"),
            row["matched"]
        ));
    }
    text
}

fn assert_complete(data: &Value) {
    assert_eq!(data["failed"], 0, "diagnostic or verdict mismatch");
}

fn write_matrix(out: &Path, data: &Value) {
    fs::write(out.join("capabilities.md"), markdown(data)).unwrap();
    fs::write(
        out.join("capabilities.json"),
        format!("{}\n", serde_json::to_string_pretty(data).unwrap()),
    )
    .unwrap();
}

#[test]
fn public_contracts() {
    let out = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target/capabilities");
    let dev = out.join("v0.6");
    fs::create_dir_all(&dev).unwrap();
    // A malformed manifest must not leave a previous success on display.
    for dir in [&out, &dev] {
        for file in ["capabilities.md", "capabilities.json"] {
            let path = dir.join(file);
            if path.is_file() {
                fs::remove_file(path).unwrap();
            }
        }
    }
    let mut data = run(&fixtures());
    write_matrix(&dev, &data);
    assert_complete(&data);
    // Derive the historical projection from the same execution, without re-running L1.
    data["rows"]
        .as_array_mut()
        .unwrap()
        .retain(|row| row["rules"] != "v0.6");
    assert_eq!(data["rows"].as_array().unwrap().len(), 72);
    data["cases"] = json!(36);
    data["evaluations"] = json!(72);
    write_matrix(&out, &data);
}

#[test]
fn raw_ledger_requires_the_same_rules() {
    let dir = fixtures();
    let suite = Suite::read(&dir);
    let case = dir.join("propagation/forward");
    for (a, b) in [
        (Rules::V04, Rules::V05),
        (Rules::V05, Rules::V04),
        (Rules::V05, Rules::V06),
        (Rules::V06, Rules::V05),
    ] {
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
    run(&dir.0);
}

#[test]
#[should_panic(expected = "allocation/box/expected.json")]
fn missing_expectation_fails() {
    let dir = CopyDir::new("missing");
    fs::remove_file(dir.0.join("allocation/box/expected.json")).unwrap();
    run(&dir.0);
}

#[test]
#[should_panic(expected = "diagnostic or verdict mismatch")]
fn wrong_diagnostic_fails() {
    let dir = CopyDir::new("wrong");
    let path = dir.0.join("allocation/box/expected.json");
    let mut changed: Value = load(&path);
    changed["diagnostics"][0]["code"] = json!("PANIC");
    fs::write(path, changed.to_string()).unwrap();
    assert_complete(&run(&dir.0));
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
