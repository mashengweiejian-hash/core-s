use super::*;

fn index(rules: Rules) -> Index {
    let mut index = Index {
        rules,
        ..Index::default()
    };
    index.scopes.insert("sample".into(), Scope::default());
    index.units.insert(
        "sample".into(),
        Unit {
            name: "sample".into(),
            src: "lib.rs".into(),
            deps: BTreeMap::new(),
            contract_macro: false,
            features: BTreeSet::new(),
        },
    );
    index
}

fn add(i: &mut Index, owner: Option<&str>, code: &str) -> String {
    let body: syn::ItemFn = syn::parse_str(code).unwrap();
    let mut key = "sample".to_owned();
    if let Some(ty) = owner {
        i.scopes.get_mut("sample").unwrap().locals.insert(ty.into());
        key.push_str("::");
        key.push_str(ty);
    }
    let id = format!("{key}::{}", body.sig.ident);
    if owner.is_some() {
        i.local.methods.insert(id.clone(), key);
    }
    i.functions.insert(
        id.clone(),
        Function {
            module: "sample".into(),
            file: "lib.rs".into(),
            body,
            contract: None,
        },
    );
    id
}

fn opaque(i: &mut Index, body: &str) -> bool {
    let id = add(i, None, &format!("fn read() {{ {body} }}"));
    i.nodes()[&id].opaque
}

#[test]
fn primitive_edges_require_the_new_rule_and_exact_shape() {
    for ty in [
        "u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "u128", "i128", "usize", "isize",
    ] {
        for order in ["le", "be"] {
            let call = format!("{ty}::from_{order}_bytes(bytes);");
            assert!(!opaque(&mut index(Rules::V10), &call));
            assert!(opaque(&mut index(Rules::V08), &call));
        }
    }
    for expr in [
        "<u16>::from_le_bytes(bytes);",
        "u16::from_le_bytes();",
        "u16::from_be_bytes(x,y);",
        "u16::from_le_bytes::<u8>(bytes);",
        "foo::u16::from_le_bytes(bytes);",
        "from_le_bytes(bytes);",
        "f32::from_le_bytes(bytes);",
        "bool::from_be_bytes(bytes);",
        "u16::from_le_bytes(unknown());",
        "struct u16; u16::from_le_bytes(bytes);",
        "fn from_be_bytes() {} from_be_bytes();",
    ] {
        assert!(opaque(&mut index(Rules::V10), expr), "{expr}");
    }
}

#[test]
fn shadowing_never_discards_a_user_edge() {
    let call = "u16::from_le_bytes(bytes);";
    for kind in 0..4 {
        let mut i = index(Rules::V10);
        let scope = i.scopes.get_mut("sample").unwrap();
        match kind {
            0 => {
                scope.locals.insert("u16".into());
            }
            1 => {
                scope.aliases.insert("u16".into(), vec!["local".into()]);
            }
            2 => {
                scope
                    .grouped
                    .insert("u16".into(), ("sample::Other".into(), Value::Null));
            }
            _ => {
                i.units
                    .get_mut("sample")
                    .unwrap()
                    .deps
                    .insert("u16".into(), "another".into());
            }
        }
        assert!(opaque(&mut i, call));
    }
    let mut i = index(Rules::V10);
    i.scopes
        .get_mut("sample")
        .unwrap()
        .locals
        .insert("from_be_bytes".into());
    let function = add(&mut i, None, "fn from_be_bytes(x:[u8;2])->u8{x[0]}");
    let applied = add(&mut i, None, "fn direct(x:[u8;2])->u8{from_be_bytes(x)}");
    assert_eq!(i.nodes()[&applied].calls, BTreeSet::from([function]));
    let callee = add(&mut i, Some("u16"), "fn from_le_bytes(x:[u8;2])->u8{x[0]}");
    let caller = add(
        &mut i,
        None,
        "fn read(bytes:[u8;2])->u8{u16::from_le_bytes(bytes)}",
    );
    assert_eq!(i.nodes()[&caller].calls, BTreeSet::from([callee]));
}

#[test]
fn self_paths_and_receivers_keep_their_concrete_owner() {
    let mut i = index(Rules::V10);
    for ty in ["First", "Second"] {
        let get = add(&mut i, Some(ty), "fn get(&self)->u8{1}");
        let limit = add(&mut i, Some(ty), "fn limit(x:u8)->u8{x}");
        let id = add(
            &mut i,
            Some(ty),
            "fn read(&self)->u8{Self::limit(self.get())}",
        );
        let explicit = add(
            &mut i,
            Some(ty),
            &format!("fn fixed()->u8{{{ty}::limit(0)}}"),
        );
        let nodes = i.nodes();
        assert_eq!(nodes[&id].calls, BTreeSet::from([get, limit.clone()]));
        assert_eq!(nodes[&explicit].calls, BTreeSet::from([limit]));
        assert!(!nodes[&id].opaque && !nodes[&explicit].opaque);
        let mut db = json!({"symbols":{(id.clone()):{"contexts":[],"opaque":false}}});
        i.diff_inventory(&mut db);
        assert_eq!(db["symbols"][&id]["opaque"], false);
    }
    let old = &mut index(Rules::V08);
    add(old, Some("First"), "fn limit(x:u8)->u8{x}");
    let older = add(old, Some("First"), "fn old()->u8{Self::limit(1)}");
    assert!(old.nodes()[&older].opaque);
    let missing = add(&mut i, Some("Second"), "fn bad(){Self::missing()}");
    assert!(i.nodes()[&missing].opaque);
}
