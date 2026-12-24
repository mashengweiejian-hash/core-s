//! Copy a pinned source set to a unique workspace sibling so that the
//! original relative SDK paths still bind. Never copy caches or credentials.
use super::*;
use core_engine::digest;
use std::{
    fs,
    path::{Path, PathBuf},
    sync::atomic::{AtomicUsize, Ordering},
};

pub(super) struct Shadow(pub PathBuf);

impl Drop for Shadow {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn edit(text: &mut String, site: &Value, op: &Value) -> Option<()> {
    let start = usize::try_from(site["start"].as_u64()?).ok()?;
    let path = op["call_path"].as_str()?;
    if !text.is_char_boundary(start) {
        return None;
    }
    if op["kind"] == "replace" {
        let mid = usize::try_from(site["callee_end"].as_u64()?).ok()?;
        let end = usize::try_from(site["end"].as_u64()?).ok()?;
        if start >= mid || mid >= end || !text.is_char_boundary(mid) {
            return None;
        }
        let args = text.get(mid..end)?;
        if !args.ends_with(')') {
            return None;
        }
        // Copy the entire original argument list exactly once, including trivia.
        let residual = if op["propagate"] == true { "?" } else { "" };
        text.replace_range(start..end, &format!("{path}{args}{residual}"));
    } else {
        let args = op["arguments"]
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        text.insert_str(start, &format!("{path}({});", args.join(",")));
    }
    Some(())
}

impl Shadow {
    pub fn stage(p: &Project, s: &Snapshot, d: &Value, op: &Value) -> Option<Self> {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let rel = Path::new(d["site"]["file"].as_str()?);
        if !s.sources.contains_key(&p.root.join(rel)) {
            return None;
        }
        let base = p.root.parent()?.join(format!(
            ".core-preview-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&base).ok()?;
        let guard = Self(base);
        let mut inputs = BTreeSet::from([p.root.join("Cargo.lock"), p.root.join("Cargo.toml")]);
        inputs.extend(p.pinned.iter().filter(|f| f.starts_with(&p.root)).cloned());
        inputs.extend(s.sources.keys().cloned());
        for src in inputs {
            let sub = src.strip_prefix(&p.root).ok()?;
            if !core_engine::source_path(&src) {
                return None;
            }
            let dst = guard.0.join(sub);
            fs::create_dir_all(dst.parent()?).ok()?;
            let mut data = fs::read(&src).ok()?;
            if s.sources.get(&src).is_some_and(|h| digest(&data) != *h) {
                return None;
            }
            if sub == rel {
                let mut text = String::from_utf8(data).ok()?;
                edit(&mut text, &d["site"], op)?;
                data = text.into_bytes();
            }
            fs::write(dst, data).ok()?;
        }
        Some(guard)
    }
    pub fn rebind(&self, p: &Project, o: &Options) -> Option<Project> {
        let q = build::metadata(o).ok()?;
        if !crate::paths::same_dir(&q.root, &self.0)
            || (o.agent_v3 && q.policy.as_ref()?.contracts != p.policy.as_ref()?.contracts)
            || q.units.len() != p.units.len()
            || q.replacements != p.replacements
            || q.bindings != p.bindings
            || ((o.agent_v2 || o.rules.supports_v4())
                && o.preview_target
                    .as_ref()
                    .is_none_or(|t| !crate::paths::same_dir(&q.target, t)))
        {
            return None;
        }
        for (id, u) in &q.units {
            let (orig, _) = p.units.iter().find(|(_, a)| {
                a.name == u.name
                    && a.deps == u.deps
                    && a.contract_macro == u.contract_macro
                    && a.src.strip_prefix(&p.root) == u.src.strip_prefix(&q.root)
            })?;
            if p.features[orig] != q.features[id] {
                return None;
            }
        }
        Some(q)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn keep_argument_bytes_and_order() {
        let mut text = "/*文*/ old(a, /* why */ b)".to_owned();
        let start = text.find("old").unwrap();
        let site = json!({"start":start,"end":text.len(),"callee_end":start+3});
        let op = json!({"kind":"replace","call_path":"crate::safe","propagate":true});
        edit(&mut text, &site, &op).unwrap();
        assert_eq!(text, "/*文*/ crate::safe(a, /* why */ b)?");
    }
}
