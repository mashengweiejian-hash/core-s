//! Native and static call-site preview. No recursive advice or cache publication.
use crate::{build, options::Options, project::Project, snapshot::Snapshot};
use core_engine::{digest, Report};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};
struct Shadow(PathBuf);
impl Drop for Shadow {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn check(p: &Project, o: &Options, s: &Snapshot, d: &Value, op: &Value) -> Option<bool> {
    let rel = Path::new(d["site"]["file"].as_str()?);
    let at = d["site"]["start"].as_u64()? as usize;
    let args = op["arguments"]
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    let call = format!("{}({});", op["call_path"].as_str()?, args.join(","));
    let folder = p.root.parent()?.join(format!(
        ".core-preview-{}-{}",
        std::process::id(),
        digest(&call)
    ));
    fs::create_dir(&folder).ok()?;
    let guard = Shadow(folder);
    let base = &guard.0;
    let mut inputs = BTreeSet::from([p.root.join("Cargo.lock"), p.root.join("Cargo.toml")]);
    inputs.extend(p.pinned.iter().filter(|f| f.starts_with(&p.root)).cloned());
    inputs.extend(s.sources.keys().cloned());
    if !s.sources.contains_key(&p.root.join(rel)) {
        return None;
    }
    for src in inputs {
        let sub = src.strip_prefix(&p.root).ok()?;
        if !core_engine::source_path(&src) {
            return None;
        }
        let dst = base.join(sub);
        fs::create_dir_all(dst.parent()?).ok()?;
        let mut data = fs::read(&src).ok()?;
        if s.sources.get(&src).is_some_and(|h| digest(&data) != *h) {
            return None;
        }
        if sub == rel {
            let mut text = String::from_utf8(data).ok()?;
            if !text.is_char_boundary(at) {
                return None;
            }
            text.insert_str(at, &call);
            data = text.into_bytes();
        }
        fs::write(dst, data).ok()?;
    }
    let mut trial = o.clone();
    trial.preview_target = Some(p.target.clone());
    trial.manifest = Some(base.join("Cargo.toml").to_str()?.into());
    let q = build::metadata(&trial).ok()?;
    if q.root != *base || q.units.len() != p.units.len() {
        return None;
    }
    for (id, u) in &q.units {
        let (orig, _) = p.units.iter().find(|(_, a)| {
            a.name == u.name
                && a.deps == u.deps
                && a.src.strip_prefix(&p.root) == u.src.strip_prefix(base)
        })?;
        if p.features[orig] != q.features[id] {
            return None;
        }
    }
    let mut r = Report::default();
    let mut src = std::collections::BTreeMap::new();
    for file in s.sources.keys() {
        let f = base.join(file.strip_prefix(&p.root).ok()?);
        src.insert(f.clone(), digest(fs::read(f).ok()?));
    }
    let key = digest(json!([s.id, rel, at, call]).to_string());
    if !build::check(&q, &trial, &key, &mut r).ok()? {
        return Some(false);
    }
    let _ = core_engine::check(
        base,
        q.units.values().cloned().collect(),
        &src,
        &Value::Null,
        trial.rules,
        &mut r,
    );
    Some(
        r.checked > 0
            && r.diagnostics.iter().all(|v| {
                v["severity"] == "warning"
                    || (v["symbol"] != ""
                        && v["symbol"] != d["symbol"]
                        && v["symbol"] != d["site"]["scope"]
                        && v["symbol"] != op["symbol"])
            }),
    )
}
pub fn verify(p: &Project, o: &Options, s: &Snapshot, report: &mut Report, stats: &mut Value) {
    let mut used = 0;
    for d in report
        .diagnostics
        .iter_mut()
        .filter(|d| d["code"] == "MUST_EXIT")
    {
        let Some(mut candidates) = d["available_operations"].as_array().cloned() else {
            continue;
        };
        candidates.retain(|v| {
            o.allowed.is_empty() || v["symbol"].as_str().is_some_and(|s| o.allowed.contains(s))
        });
        let mut proven = vec![];
        if candidates.len() + used > 8 {
            d["operations_status"] = json!("unavailable");
        } else {
            for op in candidates {
                used += 1;
                match check(p, o, s, d, &op) {
                    Some(true) => proven.push(op),
                    Some(false) => (),
                    None => {
                        proven.clear();
                        d["operations_status"] = json!("unavailable");
                        break;
                    }
                }
            }
        }
        d["available_operations"] = json!(proven);
    }
    if used > 0 {
        stats["previews"] = json!(used);
    }
}
