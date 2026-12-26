//! Direct-engine probes include ill-typed inputs to check fail-closed indexing
//! without relying on Cargo to diagnose aliases, cfg, or duplicate impls first.
use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(src: &str, expected: u8, reason: &str) {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "layouts-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let file = dir.join("lib.rs");
    fs::write(&file, src).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: file.clone(),
        contract_macro: true,
        deps: Default::default(),
        features: Default::default(),
    };
    let mut report = Report::default();
    check(
        &dir,
        vec![unit],
        &BTreeMap::from([(file.clone(), digest(src))]),
        &Value::Null,
        Rules::V06,
        &mut report,
    );
    fs::remove_file(file).unwrap();
    fs::remove_dir(dir).unwrap();
    let (code, doc) = report.finish("layout");
    assert_eq!(code, expected, "{src}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], reason, "{src}\n{doc}");
    }
}

fn inspect(decl: &str, expected: u8, why: &str) {
    probe(
        &format!(
            "{decl} #[core_contracts::contract(no_alloc, no_panic)] pub fn run(_value:Batch) {{}}"
        ),
        expected,
        why,
    );
}

#[test]
fn default_storage_and_exact_imports_only() {
    inspect(
        "use std::collections::HashMap; use std::ffi::OsString;
             use std::vec::Vec as Rows; use std::ops::Bound;
             struct Batch { data:Rows<Box<String>>, names:HashMap<String, Option<OsString>>,
                            bound:Bound<String>, path:std::path::PathBuf, marker:() }",
        0,
        "",
    );
    for ty in [
        "Vec<u8, Arena>",
        "Box<u8, Arena>",
        "Vec<std::fs::File>",
        "std::vec::Vec<Unknown>",
        "Vec<Box<Unknown>>",
        "Vec<Batch>",
        "HashMap<u8, u8, Custom>",
    ] {
        inspect(
            &format!("use std::collections::HashMap; struct Batch {{ rows:{ty} }}"),
            2,
            "UNPROVEN_HEAP_DROP",
        );
    }
    inspect(
        "use std::fs::File as String; struct Batch { rows:Vec<String> }",
        2,
        "UNPROVEN_HEAP_DROP",
    );
    inspect(
        "struct Guard; impl Drop for Guard { fn drop(&mut self){panic!()} }
             struct Batch { rows:Vec<Guard> }",
        2,
        "UNPROVEN_HEAP_DROP",
    );
}

#[test]
fn local_container_names_are_not_standard_storage() {
    inspect(
        "struct String; impl Drop for String { fn drop(&mut self){panic!()} }
             struct Batch { first:String }",
        1,
        "EXPLICIT_PANIC",
    );
    inspect(
        "struct Vec<T> { value:T } struct Batch { rows:Vec<u8> }",
        2,
        "UNPROVEN_HEAP_DROP",
    );
    inspect(
        "mod std { pub mod vec { pub struct Vec<T> { v:T } } }
             use std::vec::Vec as Rows; struct Batch { v:Rows<u8> }",
        2,
        "SHADOWED_NAME",
    );
    probe(
        "struct Vec; impl Vec { fn new()->Vec {panic!()} }
           #[core_contracts::contract(no_panic)] pub fn run(){ let _=Vec::new(); }",
        1,
        "EXPLICIT_PANIC",
    );
}

#[test]
fn receiver_and_trait_aliases_rebind_in_their_own_scopes() {
    for import in ["std::ops::Drop", "::core::ops::{Drop}"] {
        inspect(&format!("use {import}; struct Batch; impl Drop for Batch {{ fn drop(&mut self) {{panic!()}} }}"),1,"EXPLICIT_PANIC");
    }
    inspect(
        "use custom::Finalize as Drop; struct Batch; impl Drop for Batch {fn drop(&mut self){}}",
        2,
        "SHADOWED_IMPORT",
    );
    inspect(
        "type Alias=Batch; use core::ops::Drop as Finalize;
             impl Finalize for Alias {fn drop(&mut self){panic!()}} struct Batch;",
        1,
        "EXPLICIT_PANIC",
    );
    inspect("mod inner { pub struct Batch; type Alias=Batch; pub type Ticket=Alias; }
             pub use inner::Batch; impl std::ops::Drop for inner::Ticket {fn drop(&mut self){panic!()}}",
             1,"EXPLICIT_PANIC");
    inspect(
        "type Alias=Batch; struct Batch; impl Drop for Alias { fn drop(&mut self) {} }
             impl Drop for Batch {fn drop(&mut self){panic!()}}",
        2,
        "CUSTOM_DROP",
    );
    inspect(
        "struct Batch; type A=B; type B=A; impl Drop for B {fn drop(&mut self){panic!()}}",
        2,
        "UNSUPPORTED_IMPL",
    );
}

#[test]
fn only_unique_local_drop_is_implicit() {
    inspect(
        "struct Batch; trait Observer {fn drop(&mut self);}
             impl Observer for Batch {fn drop(&mut self){panic!()}}",
        0,
        "",
    );
    inspect(
        "struct Batch; impl Drop for Batch {fn drop(&self){panic!()}}",
        2,
        "CUSTOM_DROP",
    );
    inspect(
        "struct Batch; impl alien::Drop for Batch {fn drop(&mut self){}}",
        2,
        "UNMODELED_TRAIT_IMPL",
    );
    inspect(
        "struct Batch { value:std::fs::File }",
        2,
        "UNMODELED_TYPE_OR_DROP",
    );
    inspect(
        "struct Batch; impl Drop for Batch { fn drop(&mut self){let _again=Batch;} }",
        2,
        "RECURSION",
    );
}

#[test]
fn every_variant_and_field_has_to_be_known_and_active() {
    for decl in [
        "enum Batch { Known, #[cfg(feature=\"extra\")] Foreign(std::fs::File) }",
        "enum Batch { Known { #[cfg(test)] flag: bool } }",
        "struct Batch { #[cfg(test)] slot: u8 }",
    ] {
        inspect(decl, 2, "INCOMPLETE_INVENTORY");
    }
    inspect(
        "enum Batch { Text(&'static str), Hidden(std::fs::File) }",
        2,
        "UNMODELED_TYPE_OR_DROP",
    );
    inspect(
        "enum Batch<'a> { Borrow(&'a str) }",
        2,
        "UNMODELED_TYPE_OR_DROP",
    );
    inspect(
        "enum Batch { Byte(u8), Name(&'static str), Size{n:usize}, Empty }",
        0,
        "",
    );
}

#[test]
fn derived_copy_does_not_turn_into_a_second_destructor() {
    probe("#[derive(Clone,Copy)] pub enum Error { Invalid{name:&'static str}, Overflow, Count(usize) }
            fn accept(_e:Error) {}
            #[core_contracts::contract(no_panic)] pub fn run(e:Error){accept(e);accept(e);}",0,"");
}

#[test]
fn resource_state_and_terminal_transition_stay_explicit() {
    let source = |extra: &str| {
        format!(
            "enum State {{ Open, Closed }}
         #[core_contracts::contract(resource(state = state, initial = Open, terminal(Closed)))]
         pub struct Ticket {{ state: State }}
         {extra}
         #[core_contracts::contract(must_consume(ticket))] pub fn run(ticket:Ticket) {{}}"
        )
    };
    probe(
        &source("impl Drop for Ticket {fn drop(&mut self){}}"),
        1,
        "UNPAID_AT_DROP",
    );
    probe(
        &source(
            "use std::ops::Drop as Finish; type Alias=Ticket;
                   impl Finish for Alias {fn drop(&mut self){self.state=State::Closed;}}",
        ),
        0,
        "",
    );
    probe(
        &source("impl Drop for State {fn drop(&mut self){}}"),
        2,
        "UNRESOLVED_STATE_ENUM",
    );
    probe(
        &source(
            "trait Pretend {fn drop(&mut self);}
                   impl Pretend for Ticket {fn drop(&mut self){self.state=State::Closed;}}",
        ),
        2,
        "UNSUPPORTED_IMPL",
    );
    probe(
        &source(
            "impl Drop for Ticket {fn drop(&mut self){self.state=State::Closed;}}
                   impl Drop for Ticket {fn drop(&mut self){}}",
        ),
        2,
        "UNSUPPORTED_IMPL",
    );
}

#[test]
fn panic_with_an_unpaid_resource_requires_a_reachable_witness() {
    let event = |extra: &str, body: &str| {
        format!(
            "enum State {{ Open, Closed }}
             #[core_contracts::contract(resource(state=state, initial=Open, terminal(Closed)))]
             pub struct Ticket {{ state: State }}
             {extra}
             #[core_contracts::contract(must_consume(ticket))]
             pub fn run(mut ticket:Ticket, x:Option<u8>) {{ {body} }}"
        )
    };
    let pending = "x.unwrap(); ticket.state=State::Closed;";
    let close = "impl Drop for Ticket {fn drop(&mut self){self.state=State::Closed;}}";
    // On Some the explicit close followed by Drop is a second transition.
    probe(&event(close, pending), 1, "TERMINAL_REWRITE");
    probe(&event("", pending), 1, "UNWRAP");
    probe(
        &event(
            "impl Drop for Ticket {fn drop(&mut self){self.state=State::Closed;}}",
            "x.unwrap();",
        ),
        2,
        "UNMODELED_UNWIND",
    );
    probe(
        &event("", "ticket.state=State::Closed; x.unwrap();"),
        2,
        "UNMODELED_UNWIND",
    );
    probe(
        &event(
            "",
            "if x.is_some() { x.unwrap(); } ticket.state=State::Closed;",
        ),
        0,
        "",
    );
}

#[test]
fn mutable_nested_fields_retain_versions_but_not_across_writes_or_destructors() {
    let declarations = "struct Cell { count:u8 } struct Pair { left:Cell, right:Cell }";
    let check = |extra: &str, body: &str, code, why: &str| {
        probe(&format!("{declarations} {extra}
            #[core_contracts::contract(no_alloc,no_panic)] pub fn work(pair:&mut Pair) {{ {body} }}"),
            code, why);
    };
    check(
        "",
        "if pair.left.count < 255 { pair.right.count=255; let _=pair.left.count+1; }",
        0,
        "",
    );
    check(
        "",
        "if pair.left.count < 255 { pair.left.count=255; let _=pair.left.count+1; }",
        1,
        "OVERFLOW",
    );
    check(
        "impl Drop for Cell { fn drop(&mut self) { panic!() } }",
        "pair.left=Cell{count:1};",
        2,
        "BORROWED_REPLACEMENT",
    );
}
