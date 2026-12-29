use super::*;
use syn::{spanned::Spanned, Item, Visibility};

use core_spec::scalar;
use quote::ToTokens;

pub(super) fn active(meta: &syn::Meta, features: &BTreeSet<String>) -> Option<bool> {
    if meta.path().is_ident("not") {
        let inner = meta.require_list().ok()?.parse_args::<syn::Meta>().ok()?;
        if inner.path().is_ident("feature") {
            return Some(!active(&inner, features)?);
        }
    } else if meta.path().is_ident("feature") {
        if let syn::Expr::Lit(v) = &meta.require_name_value().ok()?.value {
            if let syn::Lit::Str(f) = &v.lit {
                return Some(features.contains(&f.value()));
            }
        }
    }
    None
}

// Recognize just the closed conditional contract form. Do not expand arbitrary macros.
pub(super) fn contracts(
    attrs: &mut Vec<syn::Attribute>,
    features: &BTreeSet<String>,
) -> Option<()> {
    let mut out = Vec::new();
    let mut seen = false;
    for mut attr in attrs.drain(..) {
        if attr.path().is_ident("cfg_attr") {
            let args = attr
                .parse_args_with(
                    syn::punctuated::Punctuated::<syn::Meta, syn::Token![,]>::parse_terminated,
                )
                .ok()?;
            if args.len() != 2 || !args[0].path().is_ident("feature") {
                return None;
            }
            attr.meta = args[1].clone();
            if !core_spec::is_contract(&attr) || attr.meta.require_list().is_err() {
                return None;
            }
            if !active(&args[0], features)? {
                continue;
            }
        }
        if core_spec::is_contract(&attr) && std::mem::replace(&mut seen, true) {
            return None;
        }
        out.push(attr);
    }
    *attrs = out;
    Some(())
}

// Only cfg values guaranteed by the checked target descriptions.
fn platform(meta: &syn::Meta, target: &str) -> Option<bool> {
    if meta.path().is_ident("not") {
        let inner = meta.require_list().ok()?.parse_args::<syn::Meta>().ok()?;
        return Some(!platform(&inner, target)?);
    }
    let fact = match meta.path().get_ident()?.to_string().as_str() {
        "target_arch" => target.split_once('-')?.0,
        "target_os" => "none",
        "target_pointer_width" => "64",
        "target_endian" => "little",
        "panic" => "abort",
        _ => return None,
    };
    if let syn::Expr::Lit(v) = &meta.require_name_value().ok()?.value {
        if let syn::Lit::Str(s) = &v.lit {
            return Some(s.value() == fact);
        }
    }
    None
}

fn plain(a: &syn::Attribute) -> bool {
    a.path().is_ident("doc")
        && matches!(&a.meta,syn::Meta::NameValue(m) if matches!(&m.value,syn::Expr::Lit(_)))
}
impl Index {
    pub(super) fn file(&mut self, root: &Path, module: &str, src: &Path, r: &mut Report) {
        let Ok(relative) = src.strip_prefix(root) else {
            return r.block("OUTSIDE_WORKSPACE");
        };
        let file = relative.to_string_lossy();
        if self.files.contains_key(src) || !source_path(src) || !src.is_file() {
            return r.block("AMBIGUOUS_SOURCE");
        }
        let Ok(source) = std::fs::read_to_string(src) else {
            return r.block("SOURCE_MISSING");
        };
        self.files.insert(src.to_owned(), digest(&source));
        if source.starts_with('\u{feff}') {
            return r.block("SOURCE_BOM");
        }
        let Ok(ast) = syn::parse_file(&source) else {
            return r.block("UNSUPPORTED_PARSE");
        };
        if self.rules.supports_v5() {
            if ast.shebang.is_some() {
                return r.block("FILE_ATTRIBUTE");
            }
            for a in &ast.attrs {
                if self.target.is_some() && a.path().is_ident("no_main") {
                    return r.block("UNCOVERED_NO_MAIN");
                }
                if !module.contains("::")
                    && a.path().is_ident("no_std")
                    && matches!(a.meta, syn::Meta::Path(_))
                {
                    self.local.no_std.insert(module.to_owned());
                } else if !audit::metadata(a) {
                    return r.block("FILE_ATTRIBUTE");
                }
            }
            let deps = &self.units[module.split("::").next().unwrap()].deps;
            if deps.contains_key("core") || deps.contains_key("std") {
                return r.block("SHADOWED_NAME");
            }
        } else if ast.shebang.is_some() || !ast.attrs.iter().all(plain) {
            return r.block("FILE_ATTRIBUTE");
        }
        if self.target.is_some() && !self.is_core_only(module) {
            return r.block("TARGET_REQUIRES_NO_STD");
        }
        if self.rules.supports_v8() && !module.contains("::") {
            for item in &ast.items {
                if let Item::ExternCrate(ext) = item {
                    let name = ext
                        .rename
                        .as_ref()
                        .map_or(&ext.ident, |(_, id)| id)
                        .to_string();
                    if ext.ident != "alloc"
                        || !ext.attrs.is_empty()
                        || !self.is_core_only(module)
                        || !matches!(ext.vis, Visibility::Inherited)
                        || matches!(
                            name.as_str(),
                            "std" | "core" | "core_contracts" | "_" | "Box" | "Vec"
                        )
                        || scalar(&name)
                        || name.starts_with("r#")
                        || self.units[module].deps.contains_key(&name)
                        || self.alloc.insert(module.to_owned(), name).is_some()
                    {
                        return r.block("UNVERIFIED_EXTERN");
                    }
                }
            }
        }
        let mut dir = src.parent().unwrap().to_owned();
        if module.contains("::") && src.file_name().unwrap() != "mod.rs" {
            dir.push(src.file_stem().unwrap());
        }
        self.items(root, module, &file, &dir, ast.items, r);
    }

    fn items(
        &mut self,
        root: &Path,
        module: &str,
        file: &str,
        dir: &Path,
        items: Vec<Item>,
        r: &mut Report,
    ) {
        let krate = module.split("::").next().unwrap();
        let mut scope = Scope::default();
        let local = self.rules.supports_v5();
        for mut item in items {
            let at = location(file, item.span());
            let block =
                |r: &mut Report, why: &str| r.issue("UNKNOWN", why, module, at.clone(), &[]);
            if self.rules == Rules::V10 {
                if self
                    .prepare_members(module, file, krate, &mut item)
                    .is_none()
                {
                    block(r, "INCOMPLETE_INVENTORY");
                    continue;
                }
                if let Item::Fn(f) = &mut item {
                    if contracts(&mut f.attrs, &self.units[krate].features).is_none() {
                        block(r, "INVALID_CONDITIONAL_CONTRACT");
                        continue;
                    }
                }
            }
            let (attrs, id) = match &item {
                Item::ExternCrate(_) if self.alloc.contains_key(module) => continue,
                Item::Fn(f) => (&f.attrs, Some(&f.sig.ident)),
                Item::Mod(m) => (&m.attrs, Some(&m.ident)),
                Item::Const(c) => (&c.attrs, Some(&c.ident)),
                Item::Type(t) if local => (&t.attrs, Some(&t.ident)),
                Item::Struct(s) => (&s.attrs, Some(&s.ident)),
                Item::Enum(e) => (&e.attrs, Some(&e.ident)),
                Item::Trait(t) if self.rules.supports_v6() => (&t.attrs, Some(&t.ident)),
                Item::Impl(i) => (&i.attrs, None),
                Item::Use(u) => (&u.attrs, None),
                _ => {
                    block(r, "UNSUPPORTED_ITEM");
                    continue;
                }
            };
            if self.target.is_some() && attrs.iter().any(|a| a.path().is_ident("panic_handler")) {
                block(r, "UNCOVERED_PANIC_HANDLER");
                continue;
            }
            let mut enabled = true;
            for a in attrs.iter().filter(|a| a.path().is_ident("cfg")) {
                match a.parse_args::<syn::Meta>().ok().and_then(|m| {
                    if local && m.path().is_ident("test") && matches!(m, syn::Meta::Path(_)) {
                        Some(false) // library build, never the test harness
                    } else {
                        active(&m, &self.units[krate].features)
                            .or_else(|| platform(&m, self.target.as_deref()?))
                    }
                }) {
                    Some(v) => enabled &= v,
                    None => block(r, "UNSUPPORTED_ATTRIBUTE"),
                }
            }
            if !enabled {
                if let Some(name) = id {
                    self.inactive.insert(format!("{module}::{name}"));
                }
                continue;
            }
            if matches!(
                item,
                Item::Const(_) | Item::Impl(_) | Item::Struct(_) | Item::Enum(_)
            ) {
                self.layout
                    .push((module.to_owned(), item.to_token_stream().to_string()));
            }
            if local {
                self.classify_item(module, file, &item, id, r);
                if self.rules.supports_v6() {
                    self.exports.declare(module, &item);
                }
            }
            let mut entry = None;
            let mut contract = None;
            for attr in attrs {
                if attr.path().is_ident("cfg")
                    || if local {
                        audit::passive(attr)
                    } else {
                        plain(attr)
                    }
                {
                    continue;
                }
                if local
                    && matches!(item, Item::Struct(_) | Item::Enum(_))
                    && audit::data_attr(attr)
                {
                    let key = format!("{module}::{}", id.unwrap());
                    if attr.path().is_ident("derive") {
                        self.generated.insert(key.clone());
                    }
                    self.hide_type(key, "UNMODELED_TYPE_OR_DROP");
                    continue;
                }
                if self.rules.supports_v2()
                    && core_spec::is_entry(attr)
                    && self.units[krate].contract_macro
                {
                    if let Item::Fn(f) = &item {
                        if let Ok(id) = attr
                            .meta
                            .require_list()
                            .and_then(|l| core_spec::entry(l.tokens.clone(), f))
                        {
                            if entry.replace(id.to_string()).is_some() {
                                block(r, "DUPLICATE_ENTRY")
                            }
                            continue;
                        }
                    }
                    block(r, "INVALID_ENTRY");
                    continue;
                }
                if self.mixed.is_some()
                    && matches!(&item, Item::Struct(..))
                    && self.serde_derive(krate, attr)
                {
                    let id = format!("{module}::{}", id.unwrap());
                    self.generated.insert(id.clone());
                    self.peripheral.insert(id);
                    continue;
                }
                if !core_spec::is_contract(attr) || !self.units[krate].contract_macro {
                    block(r, "UNSUPPORTED_ATTRIBUTE");
                    continue;
                }
                if contract.is_some() {
                    block(r, "DUPLICATE_ATTRIBUTE");
                    continue;
                }
                match core_spec::from_source(attr, &item) {
                    Ok(c) => contract = Some(c),
                    Err(e) => r.issue(
                        "CONTRACT",
                        &e.to_string(),
                        module,
                        location(file, e.span()),
                        &[],
                    ),
                }
            }
            let reserved = |name: &str| {
                if self.rules.supports_v8()
                    && Self::guard_reserved(self.mixed.as_ref(), krate, name)
                {
                    return true;
                }
                scalar(name)
                    || (self.rules.supports_v8()
                        && (name == "alloc" || self.alloc.get(krate).is_some_and(|a| a == name)))
                    || (local
                        && matches!(
                            name,
                            "str"
                                | "Clone"
                                | "Copy"
                                | "Debug"
                                | "Default"
                                | "Eq"
                                | "PartialEq"
                                | "Hash"
                                | "Ord"
                                | "PartialOrd"
                                | "matches"
                                | "assert"
                                | "assert_eq"
                                | "unreachable"
                                | "format"
                                | "vec"
                                | "write"
                                | "writeln"
                                | "println"
                                | "eprintln"
                                | "cfg"
                                | "include_str"
                        ))
                    || matches!(
                        name,
                        "std"
                            | "core"
                            | "core_contracts"
                            | "Ok"
                            | "Err"
                            | "Some"
                            | "None"
                            | "Result"
                            | "Option"
                            | "Drop"
                            | "drop"
                            | "Box"
                            | "panic"
                    )
                    || name.starts_with("r#")
                    || self.units[krate].deps.contains_key(name)
            };
            if let Some(id) = id {
                let key = id.to_string();
                if reserved(&key)
                    || !scope.locals.insert(key.clone())
                    || scope.aliases.contains_key(&key)
                {
                    block(r, "SHADOWED_NAME");
                }
            }
            match item {
                Item::Use(u) => {
                    let reexport = !matches!(u.vis, Visibility::Inherited);
                    if reexport && !local {
                        block(r, "REEXPORT");
                        continue;
                    }
                    let mut parts = vec![];
                    if u.leading_colon.is_some() {
                        parts.push(String::new());
                    }
                    let mut leaves = Vec::new();
                    if let Err(span) =
                        imports::flatten(&u.tree, parts, self.rules, false, &mut leaves)
                    {
                        if self.rules.supports_v3() {
                            r.issue(
                                "UNKNOWN",
                                "UNSUPPORTED_IMPORT",
                                module,
                                location(file, span),
                                &[],
                            );
                        } else {
                            block(r, "UNSUPPORTED_IMPORT");
                        }
                        continue;
                    }
                    for imports::Leaf {
                        alias,
                        parts,
                        span,
                        grouped,
                    } in leaves
                    {
                        let base = parts.iter().find(|s| !s.is_empty()).map(String::as_str);
                        if self.is_core_only(module) && matches!(base, Some("std" | "Box")) {
                            block(r, "NO_STD_PATH");
                            continue;
                        }
                        if reexport && !self.rules.supports_v6() {
                            if parts.len() < 2
                                || matches!(base, Some("core" | "std"))
                                || self.units[krate].deps.contains_key(&parts[0])
                            {
                                block(r, "REEXPORT");
                                continue;
                            }
                            self.local
                                .blocked
                                .insert(format!("{module}::{alias}"), "UNMODELED_REEXPORT");
                        }
                        let same_dep = grouped
                            && self.units[krate].deps.contains_key(&alias)
                            && parts.join("::").trim_start_matches("::") == alias;
                        let same_builtin = (grouped || local)
                            && !self.units[krate].deps.contains_key(&parts[0])
                            && resolve::standard(&parts).is_some_and(|key| {
                                key.rsplit("::").next() == Some(alias.as_str())
                                    && !self.units[krate].deps.contains_key(&alias)
                            });
                        // Importing the exact prelude Drop trait again does not
                        // shadow it. Other aliases still need ordinary resolution.
                        let same_drop = self.rules.supports_v6()
                            && !reexport
                            && alias == "Drop"
                            && !self.units[krate].deps.contains_key(&alias)
                            && matches!(
                                parts.join("::").trim_start_matches("::"),
                                "std::ops::Drop" | "core::ops::Drop"
                            );
                        // The standard str module occupies no primitive type binding.
                        let text_module = local
                            && alias == "str"
                            && matches!(parts.join("::").as_str(), "std::str" | "core::str")
                            && !self.units[krate].deps.contains_key(&parts[0]);
                        let exact_box = self.rules.supports_v8()
                            && !reexport
                            && alias == "Box"
                            && self.alloc.get(module).is_some_and(|a| {
                                parts.join("::").trim_start_matches("::")
                                    == format!("{a}::boxed::Box")
                            });
                        if (reserved(&alias)
                            && !exact_box
                            && !same_dep
                            && !same_builtin
                            && !same_drop
                            && !text_module)
                            || scope.locals.contains(&alias)
                            || scope.aliases.insert(alias.clone(), parts).is_some()
                        {
                            if grouped {
                                r.issue(
                                    "UNKNOWN",
                                    "SHADOWED_IMPORT",
                                    module,
                                    location(file, span),
                                    &[],
                                );
                            } else {
                                block(r, "SHADOWED_IMPORT");
                            }
                        } else if reexport {
                            // Delay binding until all Cargo units and visibilities are known.
                            let parts = scope.aliases.remove(&alias).unwrap();
                            if self.rules.supports_v6() {
                                self.exports.register(
                                    module,
                                    &alias,
                                    &u.vis,
                                    parts,
                                    location(file, span),
                                );
                            }
                            scope.locals.insert(alias);
                        } else if grouped {
                            self.leaves
                                .push((module.into(), alias, location(file, span)));
                        }
                    }
                }
                Item::Mod(m) => {
                    let child = format!("{module}::{}", m.ident);
                    if !matches!(m.vis, Visibility::Public(_)) {
                        self.private_modules.insert(child.clone());
                    }
                    let path = dir.join(m.ident.to_string());
                    if let Some((_, nodes)) = m.content {
                        self.items(root, &child, file, &path, nodes, r);
                    } else {
                        let a = path.with_extension("rs");
                        let b = path.join("mod.rs");
                        if a.is_file() == b.is_file() {
                            block(r, "MODULE_SOURCE");
                            continue;
                        }
                        self.file(root, &child, if a.is_file() { &a } else { &b }, r);
                    }
                }
                Item::Const(c) => {
                    if let Some(v) = constants::integer_constant(&c) {
                        self.constants.insert(format!("{module}::{}", c.ident), v);
                    } else if local {
                        self.local
                            .pending
                            .push((module.into(), file.into(), c.clone()));
                        self.local
                            .blocked
                            .insert(format!("{module}::{}", c.ident), "UNMODELED_CONSTANT");
                    } else {
                        block(r, "UNSUPPORTED_CONSTANT")
                    }
                }
                Item::Type(t) => {
                    let id = format!("{module}::{}", t.ident);
                    self.layout
                        .push((module.into(), t.to_token_stream().to_string()));
                    self.hide_type(id.clone(), "UNMODELED_TYPE_ALIAS");
                    if t.generics.params.is_empty() && t.generics.where_clause.is_none() {
                        self.local.aliases.insert(id, (module.into(), *t.ty));
                    }
                }
                Item::Fn(body) => {
                    if !local && self.mixed.is_some() && !crate::inventory::enumerable(&body) {
                        block(r, "INCOMPLETE_INVENTORY");
                    }
                    let key = format!("{module}::{}", body.sig.ident);
                    if let Some(action) = entry {
                        if !contract.as_ref().is_some_and(|q| !q.pending.is_empty()) {
                            block(r, "NO_ENTRY_CONTRACT");
                        }
                        if self
                            .actions
                            .iter()
                            .any(|(k, v)| k.split("::").next() == Some(krate) && v == &action)
                        {
                            block(r, "AMBIGUOUS_ENTRY");
                        }
                        self.actions.insert(key.clone(), action);
                    }
                    self.functions.insert(
                        key,
                        Function {
                            module: module.into(),
                            file: file.into(),
                            body,
                            contract,
                        },
                    );
                }
                Item::Struct(s) => {
                    if local && contract.is_none() {
                        self.nominal_struct(module, &s)
                    }
                    if let Some(spec) = contract.and_then(|c| c.resource) {
                        self.resources.insert(
                            format!("{module}::{}", s.ident),
                            declarations::Resource {
                                spec,
                                module: module.into(),
                                file: file.into(),
                                fields: s.fields.clone(),
                                enum_id: String::new(),
                            },
                        );
                    } else if s.generics.params.is_empty()
                        && matches!(s.fields, syn::Fields::Named(_))
                    {
                        let ints: Option<BTreeMap<_, _>> = s
                            .fields
                            .iter()
                            .map(|f| {
                                if self.rules.supports_v8()
                                    && crate::layout::fixed_array(&f.ty).is_some()
                                {
                                    return Some((
                                        f.ident.as_ref()?.to_string(),
                                        f.ty.to_token_stream().to_string(),
                                    ));
                                }
                                let syn::Type::Path(ty) = &f.ty else {
                                    return None;
                                };
                                Some((
                                    f.ident.as_ref()?.to_string(),
                                    if self.rules.supports_v2() {
                                        ty.path.to_token_stream().to_string()
                                    } else {
                                        ty.path.get_ident()?.to_string()
                                    },
                                ))
                            })
                            .collect();
                        if let Some(fields) = ints {
                            self.records
                                .insert(format!("{module}::{}", s.ident), fields);
                        }
                    }
                    if !local && s.fields.iter().any(|f| !f.attrs.is_empty()) {
                        block(r, "FIELD_ATTRIBUTE");
                    }
                }
                Item::Enum(e) => {
                    if local {
                        self.nominal_enum(module, &e);
                        continue;
                    }
                    if !e.generics.params.is_empty() {
                        block(r, "GENERIC_ENUM");
                    }
                    self.enums.insert(
                        format!("{module}::{}", e.ident),
                        e.variants.iter().map(|v| v.ident.to_string()).collect(),
                    );
                    if e.variants.iter().any(|v| {
                        (!local && !v.attrs.is_empty())
                            || v.discriminant.is_some()
                            || !v.fields.is_empty()
                    }) {
                        block(r, "ENUM_OUTSIDE_SUBSET");
                    }
                }
                Item::Trait(t) => {
                    self.layout
                        .push((module.into(), t.to_token_stream().to_string()));
                    self.dispatch
                        .traits
                        .insert(format!("{module}::{}", t.ident), t);
                }
                Item::Impl(i) => self.impls.push((module.into(), file.into(), i)),
                _ => unreachable!(),
            }
        }
        self.scopes.insert(module.into(), scope);
    }
}
