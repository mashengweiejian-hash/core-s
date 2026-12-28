use super::Index;
use syn::{Path, PathArguments};

pub(super) const ALLOC: &str = "::std::boxed::Box::new";

impl Index {
    // Both the window grammar and the evaluator use the same reserved Box
    // identity. Preserve the prelude shortcut of the older rule sets.
    pub(super) fn call_target(&self, module: &str, path: &Path) -> Result<String, &'static str> {
        if path.leading_colon.is_none() {
            let parts = path
                .segments
                .iter()
                .map(|s| s.ident.to_string())
                .collect::<Vec<_>>();
            if matches!(
                parts.join("::").as_str(),
                "Box::new" | "std::boxed::Box::new"
            ) {
                if self.is_core_only(module) {
                    return Err("NO_STD_PATH");
                }
                return Ok(ALLOC.into());
            }
        }
        self.resolve(module, path)
    }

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
        let grouped = scope.grouped.get(first);
        if let Some((canonical, _)) = grouped {
            if parts.len() == 1 {
                return Ok(canonical.clone());
            }
        }
        if let Some(prefix) = scope.aliases.get(first) {
            let mut target = prefix.clone();
            target.extend(parts.into_iter().skip(1));
            parts = target;
            imported = true;
        }
        self.resolve_parts(module, parts, imported && grouped.is_none())
    }

    pub(super) fn resolve_parts(
        &self,
        module: &str,
        parts: Vec<String>,
        imported: bool,
    ) -> Result<String, &'static str> {
        let name = self.resolve_spelling(module, parts, imported)?;
        self.exports.follow(module, name)
    }

    pub(super) fn resolve_spelling(
        &self,
        module: &str,
        mut parts: Vec<String>,
        imported: bool,
    ) -> Result<String, &'static str> {
        let scope = &self.scopes[module];
        let krate = module.split("::").next().unwrap();
        let deps = &self.units[krate].deps;
        if self.is_core_only(module)
            && parts
                .iter()
                .find(|p| !p.is_empty())
                .is_some_and(|p| matches!(p.as_str(), "std" | "Box"))
        {
            return Err("NO_STD_PATH");
        }
        if self.rules.supports_v3() && !deps.contains_key(&parts[0]) {
            if self.rules == super::Rules::V08 {
                match parts.join("::").trim_start_matches("::") {
                    "core::cmp::min" => return Ok("::core::cmp::min".into()),
                    "core::mem::size_of" => return Ok("::core::mem::size_of".into()),
                    "core::mem::forget" | "std::mem::forget" => {
                        return Ok("::core::mem::forget".into())
                    }
                    _ => (),
                }
            }
            if let Some(key) = standard(&parts) {
                return Ok(key.into());
            }
        }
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
        } else if imported && !(self.rules.supports_v6() && scope.locals.contains(name)) {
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

// Exact identities only. The synthetic leading :: cannot collide with a Cargo unit.
pub(super) fn standard(parts: &[String]) -> Option<&'static str> {
    let path = parts.join("::");
    let qualified = path.strip_prefix("::").unwrap_or(&path);
    if let Some(p) = qualified
        .strip_prefix("core::")
        .or_else(|| qualified.strip_prefix("std::"))
    {
        return match p {
            "option" => Some("::core::option"),
            "result" => Some("::core::result"),
            "option::Option" => Some("::Option"),
            "option::Option::Some" => Some("::Option::Some"),
            "option::Option::None" => Some("::Option::None"),
            "result::Result" => Some("::Result"),
            "result::Result::Ok" => Some("::Result::Ok"),
            "result::Result::Err" => Some("::Result::Err"),
            "boxed::Box" if qualified.starts_with("std::") => Some("::std::boxed::Box"),
            "boxed::Box::new" if qualified.starts_with("std::") => Some(ALLOC),
            "mem::drop" => Some("::drop"),
            _ => None,
        };
    }
    match path.as_str() {
        "Option" => Some("::Option"),
        "Some" | "Option::Some" => Some("::Option::Some"),
        "None" | "Option::None" => Some("::Option::None"),
        "Result" => Some("::Result"),
        "Ok" | "Result::Ok" => Some("::Result::Ok"),
        "Err" | "Result::Err" => Some("::Result::Err"),
        _ => None,
    }
}
