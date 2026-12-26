//! G3 uses the same public sources for cold, incremental and native checks.
use super::*;

#[path = "native.rs"]
mod native;

const ENQUEUE: &str = "sample::enqueue";
const INSTANCE: &str = "sample::emit::<sample::Buffer>";
const IMPLEMENTATION: &str = "<sample::Buffer as sample::Sink>::put";
const PUSH: &str = "::std::vec::Vec::push";

const EXTRA: &str = r#"
#[core_contracts::contract(no_alloc, no_panic)]
pub fn independent(v: &mut Vec<u8>) {
    v.push(9);
}
"#;

fn input(dir: &Path, id: &str) -> String {
    fs::read_to_string(dir.join(id).join("input.rs"))
        .unwrap()
        .replace("\r\n", "\n")
}

// Every edit has a second, independently reviewed fixture. Keep the exact
// guard diff checked so that the other declarations cannot quietly diverge.
const EDITS: [(&str, &str, &str, &str); 4] = [
    (
        "capacity/enqueue",
        "capacity/unguarded",
        "        if self.bytes.len() == self.bytes.capacity() {\n            return false;\n        }\n",
        "",
    ),
    (
        "capacity/enqueue",
        "capacity/dynamic-helper",
        "fn emit<T: Sink>(dst: &mut T,",
        "fn emit(dst: &mut dyn Sink,",
    ),
    ("utf8/enough", "utf8/one-short", ">= 2", ">= 1"),
    (
        "aliases/rechecked",
        "aliases/stale-capacity",
        "        if v.len() < v.capacity() {\n            v.push(9);\n        }",
        "        v.push(9);",
    ),
];

fn enqueue_edges(db: &Value) {
    let rows = &db["symbols"];
    assert_eq!(rows[ENQUEUE]["calls"], json!(["sample::emit"]));
    let inst = &rows["sample::emit"]["instances"][INSTANCE];
    assert_eq!(inst["ty"], "sample::Buffer");
    assert_eq!(inst["bound"], "sample::Sink");
    assert_eq!(inst["calls"], json!([IMPLEMENTATION]));
    assert_eq!(rows[IMPLEMENTATION]["contexts"], json!([ENQUEUE]));
}

fn compare_chain(suite: &Suite, dir: &Path, original: &str, edit: &str, want: Expected) {
    let mut prior = Value::Null;
    let mut initial = None;
    for (source, rc) in [(original, 0), (edit, want.exit), (original, 0)] {
        fs::write(dir.join("input.rs"), source).unwrap();
        let (warm, code, report) = suite.evaluate(dir, Rules::V06, &prior);
        let (cold, cold_code, other) = suite.evaluate(dir, Rules::V06, &Value::Null);
        assert_eq!(code, rc, "{}: {report}", want.id);
        assert_eq!(code, cold_code);
        assert_eq!(report, other);
        assert_eq!(warm.root_ids, cold.root_ids);
        assert_eq!(warm.database, cold.database);
        assert_eq!(warm.stats["reused"], json!({}));
        assert_eq!(warm.stats["executed"], json!([want.root]));
        if code == 0 {
            if want.root == ENQUEUE {
                enqueue_edges(&warm.database);
            }
            let first = initial.get_or_insert_with(|| warm.database.clone());
            assert_eq!(*first, warm.database, "restoration drift: {}", want.id);
            let (hit, status, repeated) = suite.evaluate(dir, Rules::V06, &warm.database);
            assert_eq!(status, 0);
            assert_eq!(repeated, other);
            assert_eq!(hit.database, cold.database);
            assert_eq!(hit.stats["reused"][&want.root], "footprint");
        } else {
            assert!(
                matches(&want, &warm, code, &report),
                "{}: {report}",
                want.id
            );
            assert!(warm.database.is_null());
        }
        prior = warm.database;
    }
}

#[test]
fn container_edits_invalidate_and_restore() {
    let copy = CopyDir::new("container-edits");
    let suite = Suite::read(&copy.0);
    for (safe, changed, old, new) in EDITS {
        let original = input(&copy.0, safe);
        assert_eq!(original.matches(old).count(), 1, "{safe}");
        let edit = original.replace(old, new);
        assert_eq!(input(&copy.0, changed), edit, "{changed}");
        let expected = load(&copy.0.join(changed).join("expected.json"));
        compare_chain(&suite, &copy.0.join(safe), &original, &edit, expected);
    }
    // The only change is the contents of the destructor below Box.
    let dir = copy.0.join("elements/box-panic");
    let edit = input(&copy.0, "elements/box-panic");
    let original = edit.replace("panic!(\"fuse\");", "");
    assert_ne!(edit, original);
    compare_chain(
        &suite,
        &dir,
        &original,
        &edit,
        load(&dir.join("expected.json")),
    );
}

#[test]
fn dynamic_dispatch_does_not_mask_an_independent_growth() {
    let copy = CopyDir::new("container-independent");
    let dir = copy.0.join("capacity/enqueue");
    let suite = Suite::read(&copy.0);
    let (safe, rc, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 0, "{doc}");
    for id in ["capacity/dynamic-helper", "capacity/dynamic-root"] {
        let source = input(&copy.0, id) + EXTRA;
        fs::write(dir.join("input.rs"), source).unwrap();
        let (warm, rc, report) = suite.evaluate(&dir, Rules::V06, &safe.database);
        let (cold, code, other) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        assert_eq!(rc, 1, "{report}");
        assert_eq!(rc, code);
        assert_eq!(report, other);
        assert_eq!(warm.root_ids, cold.root_ids);
        assert_eq!(warm.database, cold.database);
        assert_eq!(warm.stats["reused"], json!({}));
        let issues = report["diagnostics"].as_array().unwrap();
        assert_eq!(issues.len(), 2, "{report}");
        let find = |root: &str| issues.iter().find(|d| d["symbol"] == root).unwrap();
        let gap = find(ENQUEUE);
        assert_eq!(gap["code"], "UNKNOWN");
        assert_eq!(gap["reason"], "UNSUPPORTED_SIGNATURE");
        let violation = find("sample::independent");
        assert_eq!(violation["code"], "ALLOC");
        assert_eq!(violation["reason"], "CAPACITY_GROWTH");
        assert_eq!(violation["path"][1], PUSH);
    }
}

#[test]
fn container_guards_stay_opt_in() {
    let dir = fixtures();
    let suite = Suite::read(&dir);
    for id in [
        "capacity/enqueue",
        "utf8/enough",
        "aliases/rechecked",
        "elements/box-read",
    ] {
        let case = dir.join(id);
        let (current, rc, report) = suite.evaluate(&case, Rules::V06, &Value::Null);
        assert_eq!(rc, 0, "{report}");
        let (old, code, warm) = suite.evaluate(&case, Rules::V05, &current.database);
        let (cold, exit, other) = suite.evaluate(&case, Rules::V05, &Value::Null);
        assert_eq!(code, 2, "{id}: {warm}");
        assert_eq!(code, exit);
        assert_eq!(warm, other);
        assert_eq!(old.root_ids, cold.root_ids);
        assert_eq!(old.database, cold.database);
        assert!(old.database.is_null());
        assert_eq!(warm["status"], "UNKNOWN");
        assert_eq!(warm["coverage"]["roots"], 1);
        let issues = warm["diagnostics"].as_array().unwrap();
        assert_eq!(issues.len(), 1, "{id}: {warm}");
        let issue = &issues[0];
        assert_eq!(issue["code"], "UNKNOWN");
        if id == "capacity/enqueue" {
            // v0.5 stops at the trait declaration, before certification.
            assert_eq!(issue["reason"], "UNSUPPORTED_ITEM");
            assert_eq!(issue["symbol"], "sample");
            assert_eq!(issue["path"], json!([]));
            assert_eq!(warm["coverage"]["checked"], 0);
            assert!(old.root_ids.is_empty());
            assert!(old.stats.is_null() && cold.stats.is_null());
        } else {
            assert_eq!(issue["reason"], "UNSUPPORTED_SIGNATURE", "{id}: {warm}");
            assert_eq!(issue["symbol"], "sample::run");
            assert_eq!(issue["path"], json!(["sample::run"]));
            assert_eq!(old.root_ids, BTreeSet::from(["sample::run".into()]));
            for stats in [&old.stats, &cold.stats] {
                assert_eq!(stats["executed"], json!(["sample::run"]));
                assert_eq!(stats["reused"], json!({}));
            }
        }
    }
}

// Deliberately bypass rustc's borrow checker for this direct-L1 probe.
// No ill-typed source appears in the public matrix or native witnesses.
#[test]
fn invalidated_slice_cannot_reintroduce_old_facts() {
    let copy = CopyDir::new("container-projection");
    let dir = copy.0.join("aliases/rechecked");
    let suite = Suite::read(&copy.0);
    let source = r#"
        #[core_contracts::contract(no_alloc, no_panic)]
        pub fn run(v: &mut Vec<u8>) {
            let view = v.as_slice();
            v.clear();
            let _ = view.get(0);
        }"#;
    fs::write(dir.join("input.rs"), source).unwrap();
    let (check, rc, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 2, "{report}");
    assert_eq!(report["diagnostics"][0]["reason"], "STALE_PROJECTION");
    assert!(check.database.is_null());
}

// The dynamic arm may fail before the push arm is explored. A per-root
// refusal cannot erase a separately reachable allocation on that root.
fn branched(dir: &Path) -> String {
    let source = input(dir, "capacity/dynamic-helper");
    let (prefix, _) = source.split_once("fn enqueue(").unwrap();
    format!(
        "{prefix}fn enqueue(dst: &mut Buffer, byte: u8, dynamic: bool) {{
            if dynamic {{
                emit(dst, byte);
            }} else {{
                dst.bytes.push(byte);
            }}
        }}"
    )
}

#[test]
fn dynamic_arm_cannot_mask_an_independent_violation_on_the_same_root() {
    let copy = CopyDir::new("container-branches");
    let dir = copy.0.join("capacity/enqueue");
    let suite = Suite::read(&copy.0);
    let (safe, rc, doc) = suite.evaluate(&dir, Rules::V06, &Value::Null);
    assert_eq!(rc, 0, "{doc}");
    fs::write(dir.join("input.rs"), branched(&copy.0)).unwrap();
    for prior in [&safe.database, &Value::Null] {
        let (analysis, rc, report) = suite.evaluate(&dir, Rules::V06, prior);
        assert_eq!(rc, 1, "{report}");
        assert_eq!(analysis.root_ids, BTreeSet::from([ENQUEUE.into()]));
        let issues = report["diagnostics"].as_array().unwrap();
        assert_eq!(issues.len(), 2, "{report}");
        assert_eq!(issues[0]["reason"], "CAPACITY_GROWTH", "{report}");
        assert_eq!(issues[0]["path"][1], PUSH);
        assert_eq!(issues[1]["reason"], "UNSUPPORTED_SIGNATURE", "{report}");
        assert_eq!(issues[1]["path"][1], "sample::emit");
        assert!(analysis.database.is_null());
    }
}

// Ordinary source expressions not counted towards the independent G3 rows.
#[test]
fn sequence_state_survives_only_valid_writes() {
    let copy = CopyDir::new("container-mutations");
    let dir = copy.0.join("aliases/rechecked");
    let suite = Suite::read(&copy.0);
    let probe = |source: &str, rc: u8, why: &str| {
        fs::write(
            dir.join("input.rs"),
            source
                .replace("@", "#[core_contracts::contract(no_alloc, no_panic)]")
                .replace("!check", "#[core_contracts::contract(no_panic)]"),
        )
        .unwrap();
        let (_, code, report) = suite.evaluate(&dir, Rules::V06, &Value::Null);
        assert_eq!(code, rc, "{source}\n{report}");
        if rc != 0 {
            assert_eq!(
                report["diagnostics"][0]["reason"], why,
                "{source}\n{report}"
            )
        }
    };
    probe("trait Sink{fn push(&mut self,x:u8);} struct Holder{v:Vec<u8>} impl Sink for Holder{fn push(&mut self,x:u8){if self.v.len()<self.v.capacity(){self.v.push(x)}}} @ fn run(h:&mut Holder){h.push(1)}",0,"");
    probe("@ fn run(dst:&mut [u64],src:&[u64]){if src.len()>1152921504606846975usize {dst.copy_from_slice(src)}}",0,"");
    probe("use std::ffi::OsString; struct Options { args: Vec<OsString> } @ fn run(){let options=Options{args:vec![]}; if !options.args.is_empty(){panic!()}}",0,"");
    probe(
        "struct Buffer {bytes: Vec<u8>} @ fn run(){let mut b=Buffer{bytes:vec![]};b.bytes.push(1)}",
        1,
        "CAPACITY_GROWTH",
    );
    probe("@ fn run(rows:&mut Vec<Vec<u8>>){if !rows.is_empty(){let inner=&mut rows[0];let _=&inner[..1];}}",2,"NESTED_RANGE");
    probe("@ fn run(v:&mut Vec<u32>,x:u32){ if v.len()==v.capacity(){return} v.push(x);if v.pop().unwrap()!=x{panic!()} }",0,"");
    probe(
        "@ fn run(v:&mut Vec<Box<u8>>,x:Box<u8>){ if v.len()<v.capacity(){v.push(x);v.clear()} }",
        0,
        "",
    );
    probe(
        "@ fn run(v:&mut Vec<u8>, n:usize){if n<v.len(){v[n]=1; if v[n]!=1 {panic!()}}}",
        0,
        "",
    );
    probe(
        "@ fn run(v:&mut [usize], i:usize){if let Some(p)=v.get_mut(i){*p+=1}}",
        1,
        "OVERFLOW",
    );
    probe("@ fn run(v:&mut [u8], i:usize){if let Some(p)=v.get_mut(i){*p=2;*p+=1; if *p!=3 {panic!()}}}",0,"");
    probe("@ fn run(v:&mut [u8],i:usize){v[i]=0}", 1, "OUT_OF_BOUNDS");
    probe(
        "@ fn run(v:&mut [u8]){if v.len()>=3 {let s=&mut v[1..3];s[0]=7; if v[1]!=7 {panic!()}}}",
        0,
        "",
    );
    probe(
        "@ fn run(dst:&mut [u8],src:&[u8]){if dst.len()==src.len(){dst.copy_from_slice(src);}}",
        0,
        "",
    );
    probe("@ fn run(dst:&mut [u8],src:&[u8]){if dst.len()==1 && src.len()==1 && dst[0]==0 {dst.copy_from_slice(src); if dst[0]!=0 {panic!()}}}",2,"UNPROVEN_REACHABILITY");
    probe(
        "@ fn run(s:&mut String,t:&str){ if s.capacity()-s.len()>=t.len(){s.push_str(t)} }",
        0,
        "",
    );
    probe(
        "@ fn run(s:&mut String,c:char){ if s.capacity()-s.len()>=c.len_utf8(){s.push(c)} }",
        0,
        "",
    );
    probe("@ fn run(s:&mut String,c:char){ if s.capacity()>=8 {s.clear();s.push(c);if s.len()==1 {s.push(c);if s.len()!=2 {panic!()}}} }",0,"");
    probe("@ fn run(s:&mut String){if s.capacity()-s.len()>=4 {let old=s.len();s.push('𠮷');s.pop();if s.len()!=old{panic!()}}}",0,"");
    probe(
        r#"!check fn run(){let s=String::from("é");let _ok=&s.as_str()[..2];if s.get(..1).is_some(){panic!()}}"#,
        0,
        "",
    );
    probe(
        r#"!check fn run(){let s=String::from("é");let _bad=&s.as_str()[..1];}"#,
        1,
        "UTF8_BOUNDARY",
    );
    probe(
        "@ fn run(){let mut v:Vec<u8>=Vec::new();v.push(1)}",
        1,
        "CAPACITY_GROWTH",
    );
    probe("@ fn run(v:&mut Vec<u8>){let n=v.len();if n<v.capacity(){let a=&mut *v;a.push(1);if n<v.capacity(){v.push(2)}}}",1,"CAPACITY_GROWTH");
    probe(
        "@ fn run(s:&mut String){if s.capacity()-s.len()>=1 {s.push('界')}}",
        1,
        "CAPACITY_GROWTH",
    );
    probe(
        "struct Z; @ fn run(v:&mut Vec<Z>){ v.push(Z) }",
        2,
        "ZST_CONTAINER",
    );
    probe("struct Pair{a:u64,b:u64} @ fn run(v:&Vec<Pair>){if v.len()>0x0fff_ffff_ffff_ffffusize {panic!()}}",2,"UNPROVEN_REACHABILITY");
    probe("trait Custom{fn push(&self,x:u8);} impl Custom for Vec<u8>{fn push(&self,_x:u8){panic!()}} @ fn run(mut v:Vec<u8>){if v.len()<v.capacity(){v.push(1)}}",2,"UNSUPPORTED_IMPL");
}
