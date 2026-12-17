use super::Index;
use syn::{Path, PathArguments};

pub(super) const ALLOC: &str = "::std::boxed::Box::new";

impl Index {
    // The prefix selects exactly one package/module. A miss is never
    // retried against the workspace by the final segment of the name.
    pub(super) fn resolve(&self, module: &str, path: &Path) -> Result<String, &'static str> {
        let mut parts = Vec::new();
        for s in &path.segments {
            if !matches!(s.arguments, PathArguments::None) || s.ident.to_string().starts_with("r#")
            {
                return Err("UNSUPPORTED_PATH");
            }
            parts.push(s.ident.to_string());
        }
        if path.leading_colon.is_some() {
            parts.insert(0, String::new());
        }
        let first = parts.first().ok_or("EMPTY_PATH")?;
        let scope = &self.scopes[module];
        let mut imported = false;
        if let Some(prefix) = scope.aliases.get(first) {
            let mut target = prefix.clone();
            target.extend(parts.into_iter().skip(1));
            parts = target;
            imported = true;
        }
        let krate = module.split("::").next().unwrap();
        let deps = &self.units[krate].deps;
        let absolute = parts[0].is_empty();
        if absolute {
            if parts.join("::") == ALLOC {
                return Ok(ALLOC.into());
            }
            parts.remove(0);
        }
        let name = parts.first().ok_or("EMPTY_IMPORT")?;
        let mut i = 1;
        let base = if absolute {
            deps.get(name).cloned().ok_or("UNKNOWN_EXTERN")?
        } else if name == "crate" {
            krate.into()
        } else if name == "self" {
            module.into()
        } else if name == "super" {
            let mut parent = module;
            i = 0;
            while parts.get(i).is_some_and(|p| p == "super") {
                parent = parent.rsplit_once("::").ok_or("UNKNOWN_PARENT")?.0;
                i += 1;
            }
            parent.into()
        } else if let Some(dep) = deps.get(name) {
            dep.clone()
        } else if imported {
            return Err("UNSUPPORTED_IMPORT_CHAIN");
        } else if scope.locals.contains(name) {
            i = 0;
            module.into()
        } else {
            return Err("UNRESOLVED_CALL");
        };
        if parts[i..]
            .iter()
            .any(|p| matches!(p.as_str(), "super" | "self" | "crate"))
        {
            return Err("NONCANONICAL_PATH");
        }
        Ok(if i == parts.len() {
            base
        } else {
            format!("{base}::{}", parts[i..].join("::"))
        })
    }
}
