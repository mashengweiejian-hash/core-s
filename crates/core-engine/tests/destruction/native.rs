//! A second, instrumented copy observes drop order. The original inputs also
//! compile and execute separately, stripping only the inert SDK attributes.
use super::*;
use quote::ToTokens;

fn strip_markers(src: &str) -> String {
    src.lines()
        .filter(|line| !line.trim_start().starts_with("#[core_contracts::contract("))
        .collect::<Vec<_>>()
        .join("\n")
}

fn observe(body: &str) -> String {
    let mut file = syn::parse_file(body).unwrap();
    for item in &mut file.items {
        let syn::Item::Impl(block) = item else {
            continue;
        };
        let name = block.self_ty.to_token_stream().to_string();
        for member in &mut block.items {
            let syn::ImplItem::Fn(method) = member else {
                continue;
            };
            if method.sig.ident != "drop" {
                continue;
            }
            method
                .block
                .stmts
                .insert(0, syn::parse_quote! { super::event(#name); });
            if method.block.to_token_stream().to_string().contains("_one") {
                method
                    .block
                    .stmts
                    .push(syn::parse_quote! { std::hint::black_box(&_one); });
                method
                    .block
                    .stmts
                    .push(syn::parse_quote! { super::event("Box"); });
            }
        }
    }
    let mut text = file.to_token_stream().to_string();
    if body.contains("struct Ticket") {
        text.push_str(
            r#"
            impl Drop for Ticket {
                fn drop(&mut self) {
                    match self.state {
                        State::Open => super::event("open"),
                        State::Closed => super::event("closed"),
                    }
                }
            }
        "#,
        );
    }
    text
}

// Every supported fixture has an independent Rust witness. Only the
// instrumented copy records events. PASS still requires the full L1 proof.
fn witness(id: &str) -> (&'static str, bool, &'static [&'static str]) {
    match id {
        "moves/wild-place" => ("run(Ticket { state: State::Open });", false, &["closed"]),
        "moves/temporary" | "drop/active" => ("run();", true, &["Fuse"]),
        "moves/reverse" | "exits/break" => ("run();", true, &["Step", "Fuse"]),
        "overwrite/safe" => (
            "run();",
            false,
            &["Pair", "Step", "Reserve", "Step", "Pair", "Step", "Reserve"],
        ),
        "overwrite/field-allocation" => (
            "run();",
            false,
            &[
                "Pair", "Step", "Reserve", "Box", "Step", "Pair", "Step", "Reserve", "Box",
            ],
        ),
        "exits/loop" => ("run();", false, &["Step", "Step"]),
        "exits/return" => ("run(true);", true, &["Fuse"]),
        "exits/try" => ("let _ = run();", true, &["Fuse"]),
        "drop/heap" => (
            "run(Batch { entries: vec![Box::new(String::from(\"abc\"))] });",
            false,
            &["Batch"],
        ),
        "drop/allocate" => ("run();", false, &["Reserve", "Box"]),
        "drop/inactive" => ("run();", false, &[]),
        "drop/unpaid" => ("run(Ticket { state: State::Open });", false, &["open"]),
        _ => panic!("missing witness for {id}"),
    }
}

#[test]
fn native_destructor_witnesses() {
    let copy = CopyDir::new("native-destruction");
    let suite = Suite::read(&copy.0);
    let mut source = String::from(
        r#"
        thread_local! {
            static EVENTS: std::cell::RefCell<Vec<&'static str>> = Default::default();
        }
        fn event(name: &'static str) { EVENTS.with(|e| e.borrow_mut().push(name)); }
        fn check(expected: &[&str]) {
            EVENTS.with(|e| assert_eq!(e.take(), expected));
        }
    "#,
    );
    let mut count = 0;
    for id in &suite.cases {
        if !DESTRUCTION.contains(&id.split_once('/').unwrap().0) {
            continue;
        }
        count += 1;
        let dir = copy.0.join(id);
        let body = strip_markers(&fs::read_to_string(dir.join("input.rs")).unwrap());
        let expected: Expected = load(&dir.join("expected.json"));
        let name = id.replace(['/', '-'], "_");
        source.push_str(&format!("mod original_{name} {{\n{body}\n"));
        if expected.status == "UNKNOWN" {
            source.push_str("}\n");
            continue;
        }
        let (call, panic, events) = witness(id);
        let test = if panic {
            format!(
                r#"
                let cause = std::panic::catch_unwind(|| {{ {call} }}).unwrap_err();
                assert_eq!(cause.downcast_ref::<&str>(), Some(&"fuse"));
            "#
            )
        } else {
            call.to_owned()
        };
        source.push_str(&format!("#[test] fn witness() {{ {test} }} }}\n"));
        let observed = observe(&body);
        source.push_str(&format!(
            "mod observed_{name} {{\n{observed}\n
            #[test] fn order() {{ {test} super::check(&{events:?}); }}\n"
        ));
        if id == "exits/return" {
            source.push_str("#[test] fn uninitialized() { run(false); super::check(&[]); }\n");
        }
        source.push_str("}\n");
    }
    assert!(count >= 12);
    for (i, (from, to, _)) in CHANGES.iter().enumerate() {
        let edited = strip_markers(&SOURCE.replace(from, to));
        source.push_str(&format!("mod edit_{i} {{\n{edited}\n}}\n"));
    }
    for (i, (body, rc)) in OWNERS.iter().enumerate() {
        let guard = strip_markers(GUARD);
        let marker = if *rc == 1 {
            "#[should_panic(expected = \"armed\")]"
        } else {
            ""
        };
        source.push_str(&format!("mod owner_{i} {{\n{guard} {{ {body} }}\n#[test] {marker} fn witness() {{ run(); }} }}\n"));
    }
    let ticket = strip_markers(OBLIGATION);
    let paid = ticket.replace("// settle here", "ticket.state = State::Closed;");
    source.push_str(&format!(
        "mod paid {{\n{paid}\n}}\nmod unpaid {{\n{ticket}\n}}\n"
    ));
    for (i, (body, events)) in ORDERINGS.iter().enumerate() {
        let raw = strip_markers(&order_source(body));
        let observed = observe(&raw);
        let assertion = if *events == ["Guard"] {
            "assert_eq!(run(), Some(()));"
        } else {
            r#"let cause = std::panic::catch_unwind(run).unwrap_err();
               assert_eq!(cause.downcast_ref::<&str>(), Some(&"probe"));"#
        };
        source.push_str(&format!(
            "mod order_{i} {{\n{raw}\n#[test] fn actual() {{ {assertion} }} }}\n
             mod trace_{i} {{\n{observed}\n#[test] fn observed() {{ {assertion} super::check(&{events:?}); }} }}\n"
        ));
    }
    run_native(&copy.0, "destructors", source);
}
