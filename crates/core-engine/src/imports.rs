//! Expand exactly one use tree. Bind leaves after every Cargo unit is indexed.
use super::*;
use syn::{spanned::Spanned, UseTree};

pub(super) struct Leaf {
    pub alias: String,
    pub parts: Vec<String>,
    pub span: Span,
    pub grouped: bool,
}

pub(super) fn flatten(
    tree: &UseTree,
    mut parts: Vec<String>,
    rules: Rules,
    grouped: bool,
    out: &mut Vec<Leaf>,
) -> Result<(), Span> {
    let span = tree.span();
    let (leaf, rename) = match tree {
        UseTree::Path(p) => {
            parts.push(p.ident.to_string());
            return flatten(&p.tree, parts, rules, grouped, out);
        }
        UseTree::Group(g) if rules.supports_v3() && !g.items.is_empty() => {
            for child in &g.items {
                flatten(child, parts.clone(), rules, true, out)?;
            }
            return Ok(());
        }
        UseTree::Name(n) => (&n.ident, None),
        UseTree::Rename(r) => (&r.ident, Some(r.rename.to_string())),
        _ => return Err(span),
    };
    if leaf != "self" {
        parts.push(leaf.to_string());
    } else if !grouped || parts.last().is_none_or(String::is_empty) {
        return Err(span);
    }
    let alias = rename.unwrap_or_else(|| parts.last().unwrap().clone());
    if alias == "_" || (grouped && parts.iter().any(|s| s.starts_with("r#"))) {
        return Err(span);
    }
    out.push(Leaf {
        alias,
        parts,
        span,
        grouped,
    });
    Ok(())
}

// Empty denotes "pub". Other values name the exact subtree in which a
// declaration is visible. Never widen a target's own visibility through a use.
fn visibility(module: &str, vis: &syn::Visibility) -> Option<String> {
    let path = match vis {
        syn::Visibility::Public(_) => return Some(String::new()),
        syn::Visibility::Inherited => return Some(module.into()),
        syn::Visibility::Restricted(v) => &v.path,
    };
    let mut parts = path.segments.iter().map(|s| s.ident.to_string());
    let mut parent = match parts.next()?.as_str() {
        "crate" => module.split("::").next()?,
        "self" => module,
        "super" => module.rsplit_once("::")?.0,
        _ => return None,
    }
    .to_owned();
    for name in parts {
        if name == "super" {
            parent = parent.rsplit_once("::")?.0.to_owned();
        } else {
            parent.push_str("::");
            parent.push_str(&name);
        }
    }
    within(module, &parent).then_some(parent)
}

fn within(module: &str, parent: &str) -> bool {
    parent.is_empty()
        || module == parent
        || module
            .strip_prefix(parent)
            .is_some_and(|s| s.starts_with("::"))
}

#[derive(Default)]
pub(super) struct Exports {
    access: BTreeMap<String, String>,
    paths: BTreeMap<String, (Vec<String>, Value)>,
    bound: BTreeMap<String, String>,
}

impl Exports {
    pub(super) fn declare(&mut self, module: &str, item: &syn::Item) {
        use syn::Item;
        let (name, vis) = match item {
            Item::Fn(f) => (&f.sig.ident, &f.vis),
            Item::Const(c) => (&c.ident, &c.vis),
            Item::Mod(m) => (&m.ident, &m.vis),
            Item::Type(t) => (&t.ident, &t.vis),
            Item::Enum(e) => (&e.ident, &e.vis),
            Item::Struct(s) => (&s.ident, &s.vis),
            Item::Trait(t) => (&t.ident, &t.vis),
            _ => return,
        };
        if let Some(scope) = visibility(module, vis) {
            self.access.insert(format!("{module}::{name}"), scope);
        }
    }

    pub(super) fn register(
        &mut self,
        module: &str,
        name: &str,
        vis: &syn::Visibility,
        parts: Vec<String>,
        at: Value,
    ) {
        let id = format!("{module}::{name}");
        if let Some(scope) = visibility(module, vis) {
            self.access.insert(id.clone(), scope);
        }
        self.paths.insert(id, (parts, at));
    }

    pub(super) fn follow(&self, module: &str, name: String) -> Result<String, &'static str> {
        if self.access.is_empty() || name.starts_with("::") {
            return Ok(name);
        }
        self.walk(module, &name, None)
    }

    // The declaration module must be able to traverse every named segment.
    // A public leaf under a private module can still be exported from its
    // parent. Consumers need visibility of the alias, not its hidden spelling.
    fn walk(&self, module: &str, path: &str, export: Option<&str>) -> Result<String, &'static str> {
        let mut parts = path.split("::").peekable();
        let mut current = parts.next().ok_or("EMPTY_IMPORT")?.to_owned();
        if export.is_some() && parts.peek().is_none() {
            return Err("UNBOUND_REEXPORT");
        }
        while let Some(name) = parts.next() {
            current.push_str("::");
            current.push_str(name);
            if let Some(scope) = self.access.get(&current) {
                if !within(module, scope) {
                    return Err("INACCESSIBLE_PATH");
                }
                if parts.peek().is_none() && export.is_some_and(|out| !within(out, scope)) {
                    return Err("REEXPORT_VISIBILITY");
                }
            } else if export.is_some() {
                return Err("UNBOUND_REEXPORT");
            }
            if self.paths.contains_key(&current) {
                current = self.bound.get(&current).ok_or("REEXPORT_CYCLE")?.clone();
            }
        }
        Ok(current)
    }
}

impl Index {
    pub(super) fn trait_in_scope(&self, module: &str, trait_id: &str) -> bool {
        let scope = &self.scopes[module];
        scope.locals.iter().any(|name| {
            self.exports
                .follow(module, format!("{module}::{name}"))
                .as_deref()
                == Ok(trait_id)
        }) || scope.aliases.keys().any(|name| {
            syn::parse_str::<syn::Path>(name)
                .ok()
                .and_then(|p| self.trait_spelling(module, &p))
                .as_deref()
                == Some(trait_id)
        })
    }

    // Classifies the trait *definition* for Drop/Deref screening only.
    // A name here never authorizes dispatch, type arguments or a summary.
    pub(super) fn trait_spelling(&self, module: &str, path: &syn::Path) -> Option<String> {
        let mut here = module;
        let mut parts = Vec::new();
        if path.leading_colon.is_some() {
            parts.push(String::new());
        }
        for (i, seg) in path.segments.iter().enumerate() {
            if !seg.arguments.is_empty() && i + 1 != path.segments.len() {
                return None;
            }
            parts.push(seg.ident.to_string());
        }
        // Declarations may import a trait via a private alias in an ancestor.
        // Cap expansion even for cycles which grow the path at every hop.
        for _ in 0..48 {
            let scope = self.scopes.get(here)?;
            if parts.iter().any(|s| s.starts_with("r#")) {
                return None;
            }
            if let Some(prefix) = scope.aliases.get(parts.first()?) {
                parts.splice(0..1, prefix.iter().cloned());
                continue;
            }
            let rooted = &parts[usize::from(parts.first()?.is_empty())..];
            let first = rooted.first()?.as_str();
            if first == "core" || (first == "std" && !self.is_core_only(here)) {
                return (rooted.len() >= 2).then(|| rooted.join("::"));
            }
            if parts.len() == 1
                && !scope.locals.contains(first)
                && !self.units[here.split("::").next()?]
                    .deps
                    .contains_key(first)
                && matches!(
                    first,
                    "Drop"
                        | "AsMut"
                        | "AsRef"
                        | "Clone"
                        | "Copy"
                        | "Default"
                        | "DoubleEndedIterator"
                        | "Eq"
                        | "ExactSizeIterator"
                        | "Extend"
                        | "Fn"
                        | "FnMut"
                        | "FnOnce"
                        | "From"
                        | "FromIterator"
                        | "Into"
                        | "IntoIterator"
                        | "Iterator"
                        | "Ord"
                        | "PartialEq"
                        | "PartialOrd"
                        | "Send"
                        | "Sized"
                        | "Sync"
                        | "TryFrom"
                        | "TryInto"
                        | "Unpin"
                )
            {
                return Some(first.to_string());
            }
            let name = self.resolve_parts(here, parts, false).ok()?;
            if self.dispatch.traits.contains_key(&name) {
                return Some(name);
            }
            let (owner, alias) = name.rsplit_once("::")?;
            if !within(here, owner) {
                return None;
            }
            let (owner, scope) = self.scopes.get_key_value(owner)?;
            parts = scope.aliases.get(alias)?.clone();
            here = owner;
        }
        None
    }

    fn export_target(&self, id: &str, parts: &[String]) -> Result<String, &'static str> {
        let module = id.rsplit_once("::").unwrap().0;
        let scope = self.exports.access.get(id).ok_or("REEXPORT_VISIBILITY")?;
        // A private import can name the start of the path, but it cannot
        // itself be turned into a public export.
        let mut parts = parts.to_vec();
        if let Some(prefix) = self.scopes[module].aliases.get(&parts[0]) {
            if parts.len() == 1 {
                return Err("REEXPORT_VISIBILITY");
            }
            parts.splice(0..1, prefix.iter().cloned());
        }
        let path = self.resolve_spelling(module, parts, false)?;
        if !self.units.contains_key(path.split("::").next().unwrap()) {
            return Err("UNBOUND_REEXPORT");
        }
        self.exports.walk(module, &path, Some(scope))
    }

    fn bind_exports(&mut self, report: &mut Report) {
        // Topologically resolve the finite forwarding graph. No dependence
        // on declaration or file order, and no recursive path expansion.
        let mut pending: Vec<_> = self.exports.paths.keys().cloned().collect();
        while !pending.is_empty() {
            let before = pending.len();
            pending.retain(|id| {
                let (parts, at) = &self.exports.paths[id];
                let module = id.rsplit_once("::").unwrap().0;
                match self.export_target(id, parts) {
                    Ok(target) => {
                        self.layout.push((
                            module.into(),
                            json!(["reexport", id, parts, target, self.exports.access[id]])
                                .to_string(),
                        ));
                        self.exports.bound.insert(id.clone(), target);
                    }
                    Err("REEXPORT_CYCLE") => return true,
                    Err(why) => report.issue("UNKNOWN", why, module, at.clone(), &[]),
                }
                false
            });
            if before == pending.len() {
                for id in pending {
                    let module = id.rsplit_once("::").unwrap().0;
                    report.issue(
                        "UNKNOWN",
                        "REEXPORT_CYCLE",
                        module,
                        self.exports.paths[&id].1.clone(),
                        &[],
                    );
                }
                break;
            }
        }
    }
}

impl Index {
    pub(super) fn bind_groups(&mut self, report: &mut Report) {
        self.bind_exports(report);
        for (module, alias, at) in std::mem::take(&mut self.leaves) {
            let parts = self.scopes[&module].aliases[&alias].clone();
            let foreign_std = self.rules.supports_v5()
                && parts
                    .iter()
                    .find(|s| !s.is_empty())
                    .is_some_and(|s| matches!(s.as_str(), "std" | "core"));
            if foreign_std && resolve::standard(&parts).is_none() {
                // Cargo has checked the import. Do not invent a target or a summary.
                continue;
            }
            let result = self.resolve_parts(&module, parts, false).and_then(|key| {
                if key.starts_with("::")
                    || (self.mixed.is_some() && key.starts_with('@'))
                    || self.scopes.contains_key(&key)
                    || self.functions.contains_key(&key)
                    || self.constants.contains_key(&key)
                    || self.local.blocked.contains_key(&key)
                    || self.local.types.contains(&key)
                    || self.exports.access.contains_key(&key)
                    || self.records.contains_key(&key)
                    || self.resources.contains_key(&key)
                    || self.enums.contains_key(&key)
                    || self.variant(&key).is_some()
                {
                    Ok(key)
                } else {
                    Err("UNBOUND_IMPORT")
                }
            });
            match result {
                Ok(key) => {
                    self.scopes
                        .get_mut(&module)
                        .unwrap()
                        .grouped
                        .insert(alias, (key, at));
                }
                Err(why) => report.issue("UNKNOWN", why, &module, at, &[]),
            }
        }
    }

    pub(super) fn variant<'a>(&self, key: &'a str) -> Option<(&'a str, &'a str)> {
        let (id, tag) = key.rsplit_once("::")?;
        self.enums.get(id)?.contains(tag).then_some((id, tag))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nested_leaves_keep_their_own_ranges() {
        let text = "use pack::{io::{self as stream, read as take}, sync::{self, run}};";
        let item: syn::ItemUse = syn::parse_str(text).unwrap();
        let mut items = Vec::new();
        flatten(&item.tree, vec![], Rules::V03, false, &mut items).unwrap();
        let rows: Vec<_> = items
            .iter()
            .map(|leaf| {
                (
                    leaf.alias.as_str(),
                    leaf.parts.join("::"),
                    &text[leaf.span.byte_range()],
                )
            })
            .collect();
        assert_eq!(
            rows,
            [
                ("stream", "pack::io".into(), "self as stream"),
                ("take", "pack::io::read".into(), "read as take"),
                ("sync", "pack::sync".into(), "self"),
                ("run", "pack::sync::run".into(), "run"),
            ]
        );
        for old in [Rules::V01, Rules::V02] {
            assert!(flatten(&item.tree, vec![], old, false, &mut vec![]).is_err());
        }
    }

    #[test]
    fn a_suffix_does_not_identify_a_builtin() {
        for root in ["foreign", "crate", "self", "::other"] {
            let path: Vec<_> = format!("{root}::option::Option::Some")
                .split("::")
                .map(str::to_owned)
                .collect();
            assert!(resolve::standard(&path).is_none());
        }
    }
}
