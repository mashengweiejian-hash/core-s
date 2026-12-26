//! Inspect a closed enum without moving its owner. Only primitive copies and
//! static read-only fields can escape the pattern as bindings.
use super::*;
use crate::layout::Field;
use syn::Pat;

impl Machine<'_> {
    fn variant_tag(&self, f: &Function, path: &syn::Path, ty: &str) -> Run<String> {
        if path.leading_colon.is_none()
            && path.segments.len() == 2
            && path.segments[0].ident == "Self"
            && path.segments.iter().all(|s| s.arguments.is_none())
        {
            let owner = self.s.stack.last().and_then(|k| {
                k.strip_suffix("::<Drop>")
                    .or_else(|| self.program.local.methods.get(k).map(String::as_str))
            });
            if owner == Some(ty) {
                return Ok(path.segments[1].ident.to_string());
            }
        } else if let Ok(name) = self.program.resolve(&f.module, path) {
            if let Some((owner, tag)) = name.rsplit_once("::") {
                if owner == ty {
                    return Ok(tag.to_owned());
                }
            }
        }
        unknown(path.span(), "MATCH_VARIANT")
    }

    fn variant_binding(&self, f: &Function, pat: &Pat, kind: &Field) -> Run<Option<String>> {
        match pat {
            Pat::Wild(p) if p.attrs.is_empty() => Ok(None),
            Pat::Ident(p) if p.by_ref.is_none() && p.subpat.is_none() && p.attrs.is_empty() => {
                // Identifiers in patterns can denote constants (even lowercase)
                // or imported variants. An unresolved import is not a fresh name.
                let name = p.ident.to_string();
                let path = syn::Path::from(p.ident.clone());
                if self.program.resolve(&f.module, &path) != Err("UNRESOLVED_CALL")
                    || self.program.scopes[&f.module].aliases.contains_key(&name)
                {
                    return unknown(p.span(), "MATCH_BINDING");
                }
                if !matches!(kind, Field::Scalar(_) | Field::Static | Field::Unit) {
                    return unknown(p.span(), "PARTIAL_MOVE");
                }
                Ok(Some(name))
            }
            _ => unknown(pat.span(), "MATCH_BINDING"),
        }
    }

    pub(super) fn variant_match(&mut self, f: &Function, e: &syn::ExprMatch, id: usize) -> Run {
        if e.arms.len() > 64 {
            return unknown(e.span(), "MATCH_LIMIT");
        }
        let data = &self.s.data[id];
        let Some(active) = &data.variant else {
            return unknown(e.span(), "MATCH_DOMAIN");
        };
        let variants = &self.program.local.layouts[&data.ty].variants;
        let mut covered = BTreeSet::new();
        let mut wildcard = false;
        let mut selected = None;
        for (i, arm) in e.arms.iter().enumerate() {
            if arm.guard.is_some() || !arm.attrs.is_empty() {
                return unknown(arm.span(), "MATCH_GUARD");
            }
            let (path, patterns, rest): (_, Vec<_>, _) = match &arm.pat {
                Pat::Wild(w) if w.attrs.is_empty() => {
                    wildcard = true;
                    selected.get_or_insert((i, Vec::new()));
                    continue;
                }
                Pat::Path(p) if p.qself.is_none() && p.attrs.is_empty() => {
                    (&p.path, Vec::new(), false)
                }
                Pat::TupleStruct(p) if p.qself.is_none() && p.attrs.is_empty() => (
                    &p.path,
                    p.elems
                        .iter()
                        .enumerate()
                        .map(|(n, pat)| (n.to_string(), pat))
                        .collect(),
                    false,
                ),
                Pat::Struct(p)
                    if p.qself.is_none()
                        && p.attrs.is_empty()
                        && p.fields.iter().all(|a| a.attrs.is_empty()) =>
                {
                    (
                        &p.path,
                        p.fields
                            .iter()
                            .map(|a| (aggregates::member(&a.member), a.pat.as_ref()))
                            .collect(),
                        p.rest.is_some(),
                    )
                }
                _ => return unknown(arm.span(), "MATCH_PATTERN"),
            };
            let tag = self.variant_tag(f, path, &data.ty)?;
            let Some(fields) = variants.get(&tag) else {
                return unknown(path.span(), "MATCH_VARIANT");
            };
            if !rest && fields.len() != patterns.len() {
                return unknown(arm.span(), "MATCH_PATTERN");
            }
            let mut seen = BTreeSet::new();
            let mut names = BTreeSet::new();
            let mut bindings = vec![];
            for (name, pat) in patterns {
                let Some((_, kind)) = fields.iter().find(|(k, _)| *k == name) else {
                    return unknown(pat.span(), "MATCH_PATTERN");
                };
                if !seen.insert(name.clone()) {
                    return unknown(pat.span(), "MATCH_PATTERN");
                }
                if let Some(key) = self.variant_binding(f, pat, kind)? {
                    if !names.insert(key.clone()) {
                        return unknown(pat.span(), "MATCH_BINDING");
                    }
                    bindings.push((key, name));
                }
            }
            if &tag == active {
                selected.get_or_insert((i, bindings));
            }
            covered.insert(tag);
        }
        let Some((i, bindings)) = selected else {
            return unknown(e.span(), "MATCH_DOMAIN");
        };
        if !wildcard && covered.len() != variants.len() {
            return unknown(e.span(), "MATCH_DOMAIN");
        }
        let base = self.s.locals.len();
        let arm = &e.arms[i];
        self.s
            .trace
            .push(format!("match@{} arm {i}", e.span().start().line));
        for (key, field) in bindings {
            self.tick(arm.span())?;
            let v = self.read_member(id, &field, arm.span())?;
            self.s.locals.push((key, v));
        }
        let result = self.eval(f, &arm.body);
        if result.as_ref().err().is_none_or(Signal::exits_scope) {
            self.cleanup(base, arm.span())?;
        }
        result
    }
}
