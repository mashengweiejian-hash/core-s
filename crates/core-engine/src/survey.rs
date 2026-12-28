//! Declaration hints for onboarding. No proof walk, cache access or execution.
use super::*;

pub fn survey_library(root: &Path, unit: Unit) -> Value {
    survey_library_with_rules(root, unit, Rules::default())
}

pub fn survey_library_with_rules(root: &Path, unit: Unit, rules: Rules) -> Value {
    let mut index = Index {
        rules,
        mixed: Some(json!({})),
        ..Index::default()
    };
    let name = unit.name.clone();
    let src = unit.src.clone();
    index.units.insert(name.clone(), unit);
    let mut report = Report::default();
    index.file(root, &name, &src, &mut report);
    index.bind_groups(&mut report);
    index.bind_aliases();
    index.bind_constants(root);
    index.validate_declarations(&mut report);
    index.check_inventory(&mut report);

    let mut entries = vec![];
    for (symbol, f) in &index.functions {
        if index.local.methods.contains_key(symbol) {
            continue;
        }
        let s = &f.body.sig;
        let annotated = f.body.attrs.iter().any(core_spec::is_contract);
        let public = matches!(f.body.vis, syn::Visibility::Public(_));
        let issue = if s.unsafety.is_some()
            || s.asyncness.is_some()
            || (s.constness.is_some() && !rules.supports_v6())
            || s.variadic.is_some()
            || s.abi.is_some()
            || !s.generics.params.is_empty()
            || s.generics.where_clause.is_some()
        {
            Some("UNSUPPORTED_SIGNATURE")
        } else {
            index.local_guard(f).or_else(|| {
                f.body
                    .block
                    .stmts
                    .iter()
                    .find_map(|s| index.statement_guard(f, s))
            })
        };
        entries.push(
            json!({"symbol":symbol,"file":f.file,"line":s.ident.span().start().line,
            "annotated":annotated,"public":public,"obstacle":issue}),
        );
    }
    // Keep traversal deterministic and prefer public free functions in source order.
    entries.sort_by_key(|v| {
        (
            !v["public"].as_bool().unwrap_or(false),
            v["file"].to_string(),
            v["line"].as_u64(),
        )
    });
    let reasons: BTreeSet<_> = report
        .diagnostics
        .iter()
        .filter_map(|d| d["reason"].as_str())
        .collect();
    json!({"entries":entries,"issues":reasons,"indexed_files":index.files.len(),
        "skipped_methods":index.local.skipped.len()+index.local.methods.len()})
}
