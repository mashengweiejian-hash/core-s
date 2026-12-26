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

impl Index {
    pub(super) fn bind_groups(&mut self, report: &mut Report) {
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
