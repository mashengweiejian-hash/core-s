//! Direct L1 checks of Box ownership, including unsupported syntax that
//! deliberately bypasses rustc to exercise the engine's rejection paths.
use core_engine::{check, digest, Report, Rules, Unit};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    sync::atomic::{AtomicUsize, Ordering},
};

fn probe(decl: &str, entry: &str, expected: u8, why: &str) {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let source = format!("{decl} #[core_contracts::contract(no_alloc, no_panic)] fn run{entry}");
    let dir = std::env::temp_dir().canonicalize().unwrap().join(format!(
        "boxed-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let src = dir.join("lib.rs");
    fs::write(&src, &source).unwrap();
    let unit = Unit {
        name: "sample".into(),
        src: src.clone(),
        contract_macro: true,
        deps: Default::default(),
        features: Default::default(),
    };
    let mut report = Report::default();
    check(
        &dir,
        vec![unit],
        &BTreeMap::from([(src.clone(), digest(&source))]),
        &Value::Null,
        Rules::V06,
        &mut report,
    );
    fs::remove_file(src).unwrap();
    fs::remove_dir(dir).unwrap();
    let (code, doc) = report.finish("boxed");
    assert_eq!(code, expected, "{source}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], why, "{source}\n{doc}");
    }
}

const FUSE: &str = "struct Fuse; impl Drop for Fuse {fn drop(&mut self){panic!()}}";

#[test]
fn zero_sized_boxes_keep_destructors_but_need_no_allocation() {
    probe("", "(){let _b=Box::new(());}", 0, "");
    probe(
        "struct Empty { unit:() }",
        "(){let _b=Box::new(Empty{unit:()});}",
        0,
        "",
    );
    probe(
        "enum Single { A }",
        "(){let _b=Box::new(Single::A);}",
        0,
        "",
    );
    probe(
        "#[repr(u8)] enum Tagged { A }",
        "(){let _b=Box::new(Tagged::A);}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
    probe(FUSE, "(){let _b=Box::new(Fuse);}", 1, "EXPLICIT_PANIC");
    probe(
        "struct Guard { flag:bool } impl Drop for Guard {fn drop(&mut self){panic!()}}",
        "(){let _b=Box::new(Guard{flag:true});}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
}

#[test]
fn cleanup_follows_the_last_owner_only() {
    probe(FUSE, "(b:Box<Fuse>)->Box<Fuse>{b}", 0, "");
    probe(FUSE, "(_borrowed:&Box<Fuse>){}", 0, "");
    probe(
        FUSE,
        "(b:Box<Fuse>){let moved=b; drop(moved);}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(FUSE, "(_nested:Box<Box<Fuse>>){}", 1, "EXPLICIT_PANIC");
    probe(
        &format!("{FUSE} struct Holder {{ value:Box<Fuse> }}"),
        "(_x:Holder){}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        "struct Reserve; impl Drop for Reserve {fn drop(&mut self){let _one=Box::new(1u8);}}",
        "(_b:Box<Reserve>){}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
}

#[test]
fn scalar_box_writes_replace_only_current_facts() {
    probe(
        "",
        "(mut n:Box<u8>)->u8{*n=7; if *n!=7 {panic!()} *n}",
        0,
        "",
    );
    probe(
        "",
        "(mut n:Box<u8>){if *n==0 {*n=1; if *n==1 {panic!()}}}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        "",
        "(mut b:Box<bool>)->bool{*b=false; if *b{panic!()} *b}",
        0,
        "",
    );
    probe("", "(n:&mut Box<u16>)->u16{**n=9; **n}", 0, "");
    probe("", "(n:Box<Box<u8>>)->u8{**n}", 0, "");
    probe("", "(mut n:Box<u8>){*n=255; *n+=1;}", 1, "OVERFLOW");
}

#[test]
fn replacement_executes_the_old_payload_before_final_cleanup() {
    let decl="struct Guard { armed:bool } impl Drop for Guard {fn drop(&mut self){if self.armed {panic!()}}}";
    probe(
        decl,
        "(mut n:Box<Guard>)->Box<Guard>{*n=Guard{armed:false}; n}",
        1,
        "EXPLICIT_PANIC",
    );
}

#[test]
fn allocator_and_element_identity_are_checked_recursively() {
    probe(
        "use std::boxed::Box as Heap;",
        "(){let _n=Heap::<u8>::new(1);}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
    probe(
        "struct Arena;",
        "(){let _n=Box::<u8,Arena>::new(1u8);}",
        2,
        "BOX_LAYOUT",
    );
    probe(
        "struct Batch { value:Box<std::fs::File> }",
        "(_b:Batch){}",
        2,
        "UNPROVEN_HEAP_DROP",
    );
    for ty in [
        "Vec<Box<Fuse>>",
        "Box<Vec<Fuse>>",
        "Box<Box<std::fs::File>>",
    ] {
        probe(
            &format!("{FUSE} struct Batch {{ value:{ty} }}"),
            "(_b:Batch){}",
            2,
            "UNPROVEN_HEAP_DROP",
        );
    }
    probe(
        FUSE,
        "(b:Box<Fuse>){let _unboxed=*b;}",
        2,
        "BOX_PARTIAL_MOVE",
    );
}

#[test]
fn import_spelling_cannot_supply_a_standard_identity() {
    probe(
        "use ::std::boxed::Box as First; use First as Heap;",
        "(){let _n=Heap::<u8>::new(1);}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
    probe(
        "use std::boxed::Box as String;",
        "(){let _b=String::new(1u8);}",
        1,
        "EXPLICIT_HEAP_REQUEST",
    );
    probe(
        "struct Counter; impl Counter {fn new()->Self {panic!()}} use self::Counter as String;",
        "(){let _s=String::new();}",
        1,
        "EXPLICIT_PANIC",
    );
    probe(
        "mod std {} use std::boxed::Box as Heap;",
        "(){let _x=Heap::new(());}",
        2,
        "SHADOWED_NAME",
    );
    probe(
        "mod shadow {} use shadow as std;",
        "(){let _x=std::boxed::Box::new(());}",
        2,
        "SHADOWED_IMPORT",
    );
    probe(
        "use B as A; use A as B; struct Batch { x:A<u8> }",
        "(_b:Batch){}",
        2,
        "UNMODELED_TYPE_OR_DROP",
    );
    probe(
        "#![no_std] use std::boxed::Box as Heap;",
        "(){let _x=Heap::new(());}",
        2,
        "NO_STD_PATH",
    );
}
