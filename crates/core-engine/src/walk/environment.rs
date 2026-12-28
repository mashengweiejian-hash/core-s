//! v0.6 standard-library environment reads. No host state is consulted.
//! A read can observe absence, the empty value or any equality class of
//! nonempty Unicode / non-Unicode strings. Only equality is exposed. Each
//! class has a distinct finite, NUL-free representative on Unix.
use super::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Content {
    Absent,
    Empty,
    Unicode(usize),
    NonUnicode(usize),
}

#[derive(Default)]
pub(super) struct Environment {
    observed: BTreeMap<String, Content>,
    unicode: usize,
    non_unicode: usize,
}

impl Index {
    // Exact external identity, including ordinary aliases of std::env, its
    // functions and VarError. No fallback from a failed local resolution.
    pub(super) fn environment_symbol(&self, module: &str, p: &syn::Path) -> Option<&'static str> {
        if !self.rules.supports_v6()
            || self.is_core_only(module)
            || p.segments.iter().any(|s| !s.arguments.is_none())
        {
            return None;
        }
        let scope = &self.scopes[module];
        let deps = &self.units[module.split("::").next()?].deps;
        let mut parts: Vec<_> = p.segments.iter().map(|s| s.ident.to_string()).collect();
        if p.leading_colon.is_none() {
            let root = parts.first()?;
            if scope.locals.contains(root) || deps.contains_key(root) {
                return None;
            }
            if let Some(prefix) = scope.aliases.get(root) {
                parts.splice(..1, prefix.iter().cloned());
                if parts.first()?.is_empty() {
                    parts.remove(0);
                }
            }
        }
        if deps.contains_key("std")
            || scope.locals.contains("std")
            || scope.aliases.contains_key("std")
        {
            return None;
        }
        match parts.join("::").as_str() {
            "std::env::var_os" => Some("var_os"),
            "std::env::var" => Some("var"),
            "std::env::VarError::NotUnicode" => Some("NotUnicode"),
            "std::env::VarError::NotPresent" => Some("NotPresent"),
            _ => None,
        }
    }
}

impl Val {
    pub(super) fn environment_result(&self) -> bool {
        matches!(self, Self::Sum("Ok", v) if matches!(**v, Self::Env(_)))
            || matches!(self, Self::Sum("Err", v) if matches!(**v, Self::Sum("NotPresent"|"NotUnicode",_)))
    }
}

impl Machine<'_> {
    pub(super) fn environment_read(&mut self, op: &str, args: &[Val], at: Span) -> Run {
        use Content::*;
        let [Val::Text(Some(key))] = args else {
            return unknown(at, "ENV_KEY");
        };
        // Avoid platform-specific key syntax, length limits and NUL handling.
        if key.is_empty()
            || key.len() > 128
            || !key.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        {
            return unknown(at, "ENV_KEY");
        }
        let env = &self.s.environment;
        // All previous classes are possible, plus one fresh representative
        // per kind. Class reuse models equality, not stability across reads.
        let mut cases = vec![
            Unicode(env.unicode + 1),
            NonUnicode(env.non_unicode + 1),
            Absent,
            Empty,
        ];
        if env.observed.is_empty() {
            cases.swap(0, 1);
        }
        cases.extend((1..=env.unicode).map(Unicode));
        cases.extend((1..=env.non_unicode).map(NonUnicode));
        let key_id = if cfg!(windows) {
            key.to_ascii_uppercase()
        } else {
            key.clone()
        };
        let previous = env.observed.get(&key_id).copied();
        if let Some(i) = cases.iter().position(|value| Some(*value) == previous) {
            cases.swap(0, i);
        }
        let value = cases[self.choose(cases.len())?];
        let env = &mut self.s.environment;
        match value {
            Unicode(n) => env.unicode = env.unicode.max(n),
            NonUnicode(n) => env.non_unicode = env.non_unicode.max(n),
            _ => (),
        }
        // Explore changes even for successive reads of the same key. A
        // witness requiring a concurrent change isn't a fixed-environment
        // counterexample. Unix byte witnesses don't establish Windows WTF-16.
        if previous.is_some_and(|v| v != value) || (!cfg!(unix) && matches!(value, NonUnicode(_))) {
            self.s.approximate = true;
        }
        env.observed.insert(key_id, value);
        self.s
            .trace
            .push(format!("std::env::{op}({key})={value:?}"));
        if self.s.no_alloc {
            // Even an unsuccessful lookup may need scratch storage. A
            // nonempty owned result, however, requires a new allocation.
            return if matches!(value, Unicode(_) | NonUnicode(_)) {
                Err(Signal::Stop("ALLOC", "ENV_OWNED_VALUE", at))
            } else {
                unknown(at, "ENV_STORAGE")
            };
        }
        Ok(match (op, value) {
            ("var_os", Absent) => Val::sum("None", Val::Env(Absent)),
            ("var_os", v) => Val::sum("Some", Val::Env(v)),
            ("var", Absent) => Val::sum("Err", Val::sum("NotPresent", Val::Unit)),
            ("var", v @ NonUnicode(_)) => Val::sum("Err", Val::sum("NotUnicode", Val::Env(v))),
            ("var", v) => Val::sum("Ok", Val::Env(v)),
            _ => return unknown(at, "ENV_READ"),
        })
    }

    pub(super) fn environment_pair(&mut self, f: &Function, pair: &syn::ExprTuple) -> Run {
        let first = self.eval(f, &pair.elems[0])?;
        if !first.environment_result() {
            return unknown(pair.span(), "UNSUPPORTED_EXPRESSION");
        }
        let second = self.eval(f, &pair.elems[1])?;
        if !second.environment_result() {
            return unknown(pair.span(), "UNSUPPORTED_EXPRESSION");
        }
        Ok(Val::EnvPair(Box::new([first, second])))
    }
}
