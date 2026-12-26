//! Direct-engine probes. Invalid paths deliberately bypass rustc to check
//! that a partial index cannot certify an otherwise independent entry.
use core_engine::{check, digest, Analysis, Report, Rules, Unit};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn run(src: &str, dependency: Option<&str>, rule: Rules, prior: &Value) -> (u8, Value, Analysis) {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "reexport-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let mut units = Vec::new();
    let mut files = BTreeMap::new();
    for (name, code) in [("app", Some(src)), ("provider", dependency)] {
        let Some(code) = code else { continue };
        let src = dir.join(format!("{name}.rs"));
        fs::write(&src, code).unwrap();
        files.insert(src.clone(), digest(code));
        let mut deps = BTreeMap::new();
        if name == "app" && dependency.is_some() {
            deps.insert("wire".to_string(), "provider".to_string());
        }
        units.push(Unit {
            name: name.into(),
            src,
            contract_macro: true,
            features: Default::default(),
            deps,
        });
    }
    let mut report = Report::default();
    let result = check(&dir, units, &files, prior, rule, &mut report);
    for path in files.keys() {
        fs::remove_file(path).unwrap();
    }
    fs::remove_dir(dir).unwrap();
    let (exit, event) = report.finish("reexport");
    (exit, event, result)
}

#[test]
fn type_in_signature_follows_defining_scope_only_under_v06() {
    let src = "mod inner { type Word=u8; pub type Error=Word; }
               pub use inner::Error;
               mod child {
                   use crate::Error;
                   #[core_contracts::contract(no_panic)]
                   pub fn run(n:Error)->bool {n>0}
               }";
    let (exit, event, _) = run(src, None, Rules::V05, &Value::Null);
    assert_eq!(exit, 2, "{event}");
    assert_eq!(event["diagnostics"][0]["reason"], "UNMODELED_REEXPORT");
    let (exit, event, _) = run(src, None, Rules::V06, &Value::Null);
    assert_eq!(exit, 0, "{event}");
}

#[test]
fn exported_layout_requires_a_known_element_destructor() {
    let src = "mod inner {pub struct Error { bytes:Vec<u8> }}
               pub use inner::Error;
               #[core_contracts::contract(no_panic)]
               pub fn inspect(_value:Error) {}";
    let (exit, event, safe) = run(src, None, Rules::V06, &Value::Null);
    assert_eq!(exit, 0, "{event}");
    let changed = src.replace("Vec<u8>", "Vec<std::fs::File>");
    let (exit, event, _) = run(&changed, None, Rules::V06, &safe.database);
    assert_eq!(exit, 2, "{event}");
    assert_eq!(event["diagnostics"][0]["reason"], "UNPROVEN_HEAP_DROP");
}

#[test]
fn module_forwarding_and_package_rename_do_not_expose_hidden_names() {
    let lib = "mod inner { pub mod api { #[core_contracts::contract(no_panic)] pub fn read(n:u8)->u8{n} } }
               pub use inner::api as public;";
    let src = "pub use wire::public::{read as get};
               #[core_contracts::contract(no_panic)]
               pub fn run(n:u8)->u8{get(n)}";
    let (exit, event, pass) = run(src, Some(lib), Rules::V06, &Value::Null);
    assert_eq!(exit, 0, "{event}");
    assert_eq!(
        pass.database["symbols"]["app::run"]["calls"],
        json!(["provider::inner::api::read"])
    );
    let missing = lib.replace("#[core_contracts::contract(no_panic)]", "");
    let (exit, event, _) = run(src, Some(&missing), Rules::V06, &pass.database);
    assert_eq!(exit, 2, "{event}");
    assert_eq!(event["diagnostics"][0]["reason"], "MISSING_CONTRACT");
    for wrong in ["wire::inner::api", "provider::public", "other::public"] {
        let src = src.replace("wire::public", wrong);
        let (exit, event, _) = run(&src, Some(lib), Rules::V06, &pass.database);
        assert_eq!(exit, 2, "{event}");
    }
}

#[test]
fn invalid_exports_never_certify_an_unrelated_root() {
    let declarations = [
        ("mod a {pub fn f(){}} pub use a::*;", "UNSUPPORTED_IMPORT"),
        (
            "pub use self::a as b; pub use self::b as a;",
            "REEXPORT_CYCLE",
        ),
        (
            "mod m {pub fn f(){} pub fn g(){}} pub use m::{f as a,g as a};",
            "SHADOWED_IMPORT",
        ),
        ("mod m {fn f(){}} pub use m::f;", "INACCESSIBLE_PATH"),
        (
            "mod m {pub(crate) fn f(){}} pub use m::f;",
            "REEXPORT_VISIBILITY",
        ),
        ("mod m {} pub use m::missing;", "UNBOUND_REEXPORT"),
        ("mod m {} pub use m as public;", "REEXPORT_VISIBILITY"),
    ];
    for (decl, reason) in declarations {
        let src = format!("{decl} #[core_contracts::contract(no_panic)] pub fn run(){{}}");
        let (exit, event, result) = run(&src, None, Rules::V06, &Value::Null);
        assert_eq!(exit, 2, "{event}");
        assert_eq!(event["diagnostics"][0]["reason"], reason, "{event}");
        assert!(result.database.is_null());
    }
}

#[test]
fn changing_one_forwarding_edge_revokes_the_prior_proof() {
    let src = "pub fn left(n:u8)->u8{n}
               pub fn right(n:u8)->u8{let _b=Box::new(n); n}
               mod bridge {pub(crate) use super::left as read;}
               pub(crate) use bridge::read as relay;
               #[core_contracts::contract(no_alloc)]
               pub fn run(n:u8)->u8{relay(n)}";
    let mut prior = Value::Null;
    for (edge, exit) in [("left", 0), ("right", 1), ("left", 0)] {
        let source = src.replace("super::left", &format!("super::{edge}"));
        let (rc, event, warm) = run(&source, None, Rules::V06, &prior);
        let (cold_rc, cold_event, cold) = run(&source, None, Rules::V06, &Value::Null);
        assert_eq!(rc, exit, "{event}");
        assert_eq!((rc, &event), (cold_rc, &cold_event));
        assert_eq!(warm.database, cold.database);
        if exit == 1 {
            assert_eq!(warm.stats["executed"], json!(["app::run"]));
            assert_eq!(event["diagnostics"][0]["code"], "ALLOC");
            assert_eq!(event["diagnostics"][0]["path"][1], "app::right");
        } else {
            assert_eq!(
                warm.database["symbols"]["app::run"]["calls"],
                json!(["app::left"])
            );
        }
        prior = warm.database;
    }
}

#[test]
fn private_import_chains_do_not_hide_drop_or_deref() {
    for (src, expected, why) in [
        (
            "use std::ops::Drop as Retire;
          mod child {
              use super::Retire as Release;
              pub struct Ticket;
              impl Release for Ticket {fn drop(&mut self){panic!()}}
          }
          pub use child::Ticket;",
            1,
            "EXPLICIT_PANIC",
        ),
        (
            "use std::ops::{Deref as Read};
          pub struct Ticket {v:u8}
          impl Read for Ticket {type Target=u8; fn deref(&self)->&u8 { &self.v }}",
            2,
            "UNMODELED_DEREF",
        ),
    ] {
        let source =
            format!("{src} #[core_contracts::contract(no_panic)] pub fn inspect(_x:Ticket) {{}}");
        let (rc, event, _) = run(&source, None, Rules::V06, &Value::Null);
        assert_eq!(rc, expected, "{event}");
        assert_eq!(event["diagnostics"][0]["reason"], why, "{event}");
        if expected == 1 {
            assert_eq!(
                event["diagnostics"][0]["path"][1],
                "app::child::Ticket::<Drop>"
            );
        }
    }
}

// The only edit is the imported trait in a module with no type declarations.
#[test]
fn changing_imports_in_a_function_only_module_revokes_dispatch() {
    let src = "pub struct Buffer;
        pub trait A {fn put(&self);}
        pub trait B {fn put(&self);}
        impl A for Buffer {fn put(&self){}}
        impl B for Buffer {fn put(&self){panic!()}}
        mod api { use super::A; #[core_contracts::contract(no_panic)]
            pub fn run(b:&super::Buffer){b.put();} }";
    let mut prior = Value::Null;
    for (name, code) in [("A", 0), ("B", 1), ("A", 0)] {
        let input = src.replace("use super::A;", &format!("use super::{name};"));
        let (rc, event, hot) = run(&input, None, Rules::V06, &prior);
        let (cold_rc, cold_event, cold) = run(&input, None, Rules::V06, &Value::Null);
        assert_eq!(rc, code, "{event}");
        assert_eq!((rc, event), (cold_rc, cold_event));
        assert_eq!(hot.database, cold.database);
        prior = hot.database;
    }
}

#[test]
fn hidden_candidates_cannot_select_a_harmless_mutable_inherent_method() {
    for (extra,why) in [
        ("trait Extra<T>{ fn hit(&self){panic!()} } impl Extra<u8> for Row {}", "TRAIT_SIGNATURE"),
        ("impl Iterator for Row {type Item=u8;fn next(&mut self)->Option<u8>{panic!()}}", "AMBIGUOUS_METHOD"),
        ("mod m { pub trait T{fn hit(&self);} impl T for crate::Row {fn hit(&self){panic!()}} }
           use m as alias; use alias::T;", "AMBIGUOUS_METHOD"),
        ("trait A {type Associated; fn hit(&self);} impl A for Row { type Associated=u8; fn hit(&self){panic!()} }", "TRAIT_SIGNATURE")
    ] {
        let src=format!("pub struct Row; {extra} impl Row {{fn hit(&mut self){{}}}}
            #[core_contracts::contract(no_panic)] pub fn run(mut r:Row) {{r.hit();}}");
        let src=if extra.contains("Iterator") {src.replace("hit","count")}else{src};
        let (rc,doc,_)=run(&src,None,Rules::V06,&Value::Null);
        assert_eq!(rc,2,"{doc}");
        assert_eq!(doc["diagnostics"][0]["reason"],why,"{doc}");
    }
}

#[test]
fn qualified_static_and_mismatched_signature() {
    let src = "mod defs {pub trait Check {fn check(x:u8);} pub struct Sensor;
        impl Check for Sensor { fn check(y:u8){panic!()} }}
        pub use defs::{Check as Guard, Sensor};
        #[core_contracts::contract(no_panic)] pub fn run(){<Sensor as Guard>::check(1);}";
    for (ty, code, why) in [("u8", 1, "EXPLICIT_PANIC"), ("u16", 2, "TRAIT_SIGNATURE")] {
        let input = src.replace("y:u8", &format!("y:{ty}"));
        let (rc, doc, _) = run(&input, None, Rules::V06, &Value::Null);
        assert_eq!(rc, code, "{doc}");
        assert_eq!(doc["diagnostics"][0]["reason"], why);
    }
}

#[test]
fn concrete_mutation_is_visible_after_return_and_explicit_type_must_match() {
    let src = "pub struct Row {value:u8}
        pub struct Other;
        trait Sink {fn put(&mut self, x:u8);}
        impl Sink for Row {fn put(&mut self, x:u8){self.value=x;}}
        fn emit<T:Sink>(dst:&mut T,x:u8){dst.put(x);}
        #[core_contracts::contract(no_panic)] pub fn run(r:&mut Row){
            r.value=1; emit::<Row>(r, 7); if r.value==7 { panic!() }
        }";
    for (chosen, rc, why) in [
        ("Row", 1, "EXPLICIT_PANIC"),
        ("Other", 2, "GENERIC_ARGUMENT"),
    ] {
        let input = src.replace("::<Row>", &format!("::<{chosen}>"));
        let (actual, doc, _) = run(&input, None, Rules::V06, &Value::Null);
        assert_eq!(actual, rc, "{doc}");
        assert_eq!(doc["diagnostics"][0]["reason"], why, "{doc}");
    }
}

#[test]
fn borrowing_a_local_keeps_writes_visible() {
    let src = "struct Row {value:u8}
        trait Sink {fn put(&mut self,x:u8);}
        impl Sink for Row {fn put(&mut self,x:u8){self.value=x;}}
        fn emit<T:Sink>(dst:&mut T,x:u8){dst.put(x);}
        #[core_contracts::contract(no_panic)] pub fn run(){
            let mut r=Row{value:0}; emit(&mut r, 2); if r.value == 2 {panic!()}
        }";
    let (rc, doc, _) = run(src, None, Rules::V06, &Value::Null);
    assert_eq!(rc, 1, "{doc}");
    assert_eq!(doc["diagnostics"][0]["reason"], "EXPLICIT_PANIC");
}
