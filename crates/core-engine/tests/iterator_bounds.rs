//! Cross-check induction boundaries beyond the public examples.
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
        "traversal-{}-{}",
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
    let (code, doc) = report.finish("traversal");
    assert_eq!(code, expected, "{source}\n{doc}");
    if expected != 0 {
        assert_eq!(doc["diagnostics"][0]["reason"], why, "{source}\n{doc}");
    }
}

#[test]
fn captures_are_read_only_and_cursor_state_is_not_a_copy() {
    probe("struct Count { n:u8 } impl Drop for Count {fn drop(&mut self){}} impl Count { fn bump(&mut self) {if self.n == 3 {panic!()} self.n = self.n + 1;} }",
    "(xs:&[u8]) {let mut count=Count{n:0}; let _=xs.iter().map(|x|{count.bump(); *x}).any(|_|false);}",2,"ITERATOR_CAPTURE");
    probe("", "(xs:&[u8]){if xs.len()==3 {let mut it=xs.iter(); for _ in 0usize..17usize {let _=it.next();} if it.next().is_none(){panic!()}}}",2,"LOOP_CARRIED_STATE");
    probe(
        "",
        "(xs:&[u8]) { let _=xs.iter().enumerate().any(|(i,_)|{if i==513 {panic!()} false}); }",
        2,
        "UNPROVEN_REACHABILITY",
    );
    probe("", "(xs:&[u8]){let mut it=xs.iter(); let _=it.try_fold(0u8,|a,v| if *v == 0 {Err(a)} else {Ok(*v)});}",0,"");
}

#[test]
fn windows_and_primitive_prefixes_are_total() {
    probe("", "(xs:&[usize],n:usize)->bool {xs.iter().all(|&x|x<n) && xs.windows(2).all(|p|matches!(p,[lo,hi] if lo<hi))}",0,"");
    probe(
        "",
        "(xs:&[u8]) -> bool { xs.windows(0).all(|_|true) }",
        1,
        "ZERO_WINDOW",
    );
    probe("", "(xs:&[usize])->bool{for (i,&v) in xs.iter().enumerate(){if xs.iter().take(i).any(|&a|a==v){return false}} true}",0,"");
    probe("", "(xs:&[usize])->bool{let mut limit=0; for &n in xs { if n>limit{return false} limit=limit.max(n+1); } true}",0,"");
    probe(
        "",
        "(xs:&[usize])->bool{let mut limit=0; for &n in xs { limit=limit.max(n+1); } true}",
        1,
        "OVERFLOW",
    );
}

#[test]
fn text_and_vector_sources_are_closed() {
    probe(
        "",
        "(xs:&Vec<u16>, key:u16)->bool{xs.iter().map(|&v|v).find(|v|*v==key).is_some()}",
        0,
        "",
    );
    probe(
        "",
        "(xs:&str, key:&str)->bool{xs.lines().map(|s|s.trim()).any(|s|s==key)}",
        0,
        "",
    );
    probe(
        "",
        "(xs:&String)->bool{xs.chars().all(|c|c.len_utf8()<=4)}",
        0,
        "",
    );
    probe(
        "",
        r#"()->bool{"文x".chars().any(|c|{if c=='x'{panic!()} true})}"#,
        0,
        "",
    );
    probe(
        "",
        r#"()->bool{"文x".chars().any(|c|{if c=='x'{panic!()} false})}"#,
        1,
        "EXPLICIT_PANIC",
    );
    probe("", "(rows:&Vec<Vec<u8>>) {if !rows.is_empty(){let row=&rows[0];if row.is_empty(){let _=row[0];}}}",1,"OUT_OF_BOUNDS");
    probe(
        "",
        "(xs:&[u8]){let mut it=xs.iter().map(|x|*x);let _=it.find(|v|*v==7);}",
        0,
        "",
    );
}

#[test]
fn eager_arguments_and_deferred_allocations_are_separate() {
    probe("", "(xs:&[u8]){let _=xs.iter().map(|x| vec![*x]);}", 0, "");
    probe(
        "",
        "(xs:&[u8]){let _=xs.iter().map(|x| {let _heap=vec![*x];true}).any(|x|x);}",
        1,
        "VECTOR_ALLOCATION",
    );
    probe(
        "",
        "(xs:&[u8]){let _=xs.iter().map(|x| *x).take(0).any(|_| panic!());}",
        0,
        "",
    );
    probe(
        "",
        "(xs:&[u8]){let _=xs.iter().map(|x| *x).map(|v| v==0).any(|found|found);}",
        0,
        "",
    );
    probe(
        "",
        "(xs:&[u8])->Option<u8>{xs.iter().try_fold(0,|a,x|Some(a+*x))}",
        1,
        "OVERFLOW",
    );
}
