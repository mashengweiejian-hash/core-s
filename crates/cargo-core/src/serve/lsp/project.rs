//! A projection borrows just one publication. Files are read only for spans
//! already bound to it, never from a client-supplied filename or command.
use super::location;
use serde_json::{json, Map, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Component, Path, PathBuf},
};

type Rows = Map<String, Value>;

struct View<'a> {
    root: &'a Path,
    pins: &'a Value,
    utf8: bool,
    files: BTreeMap<PathBuf, String>,
}

fn bytes(span: &Value) -> Option<(usize, usize)> {
    let start = usize::try_from(span["start"].as_u64()?).ok()?;
    let end = usize::try_from(span["end"].as_u64()?).ok()?;
    (start < end).then_some((start, end))
}

impl<'a> View<'a> {
    fn new(root: &'a Path, pins: &'a Value, utf8: bool) -> Self {
        Self {
            root,
            pins,
            utf8,
            files: BTreeMap::new(),
        }
    }

    fn file(&mut self, span: &Value) -> Option<PathBuf> {
        let name = Path::new(span["file"].as_str()?);
        if name.as_os_str().is_empty()
            || !name.components().all(|c| matches!(c, Component::Normal(_)))
        {
            return None;
        }
        let file = self.root.join(name);
        if let std::collections::btree_map::Entry::Vacant(entry) = self.files.entry(file.clone()) {
            if !location::safe(&file) || !file.is_file() {
                return None;
            }
            // Even an edit restored between the two workspace freshness
            // fences must not skew byte offsets while rendering this reply.
            let hash = self
                .pins
                .get(file.to_str()?)
                .or_else(|| self.pins.get(file.canonicalize().ok()?.to_str()?))
                .or_else(|| {
                    self.pins.as_object()?.iter().find_map(|(name, hash)| {
                        crate::paths::source(Some(name), &file).then_some(hash)
                    })
                })?
                .as_str()?;
            let text = fs::read_to_string(&file).ok()?;
            if core_engine::digest(&text) != hash {
                return None;
            }
            entry.insert(text);
        }
        Some(file)
    }

    fn at(&mut self, span: &Value) -> Option<Value> {
        let (start, end) = bytes(span)?;
        let file = self.file(span)?;
        let uri = location::uri(&file)?;
        let range = location::range(&self.files[&file], start, end, self.utf8)?;
        Some(json!({"uri":uri,"range":range}))
    }

    fn point(&mut self, symbol: &str, span: &Value) -> Value {
        match self.at(span) {
            Some(at) => json!({"symbol":symbol,"location":at}),
            None => json!({"symbol":symbol,"reason":"UNRESOLVED_LOCATION"}),
        }
    }

    // Match only a bound identifier or a uniquely attributed finding. In
    // particular, never search the text for a name or snap to a nearby token.
    fn select<'b>(
        &mut self,
        rows: &'b Rows,
        issues: &'b [Value],
        method: &str,
        p: &Value,
    ) -> Option<(&'b str, &'b Value)> {
        if method != "textDocument/hover" && p.get("symbol").is_some() {
            let name = p["symbol"].as_str()?;
            let (id, row) = if let Some(pair) = rows.get_key_value(name) {
                pair
            } else {
                let suffix = format!("::{name}");
                let mut matched = rows.iter().filter(|(id, _)| id.ends_with(&suffix));
                let pair = matched.next()?;
                if matched.next().is_some() {
                    return None;
                }
                pair
            };
            return Some((id, &row["span"]));
        }
        let file = location::path(p["textDocument"]["uri"].as_str()?)?;
        let relative = file.strip_prefix(self.root).ok()?;
        let mut offset = None;
        let mut contains = |span: &Value| -> Option<bool> {
            if Path::new(span["file"].as_str()?) != relative {
                return None;
            }
            let (lo, hi) = bytes(span)?;
            if offset.is_none() {
                self.file(span)?;
                offset = location::offset(self.files.get(&file)?, &p["position"], self.utf8);
            }
            Some((lo..hi).contains(&offset?))
        };
        let mut ids = rows
            .iter()
            .filter(|(_, row)| contains(&row["span"]) == Some(true));
        if let Some((key, row)) = ids.next() {
            return ids.next().is_none().then_some((key, &row["span"]));
        }
        let mut matches = issues
            .iter()
            .filter(|d| d["source"] == "core" && contains(&d["span"]) == Some(true));
        let hit = matches.next()?;
        let id = hit["symbol"].as_str()?;
        if matches.next().is_some() || !rows.contains_key(id) {
            return None;
        }
        // At the failing call site, ask who reaches the innermost observed
        // local frame. Do not skip an unknown edge to reach a later frame.
        if method == "core/impact" {
            let owner = stack(rows, hit)
                .map_while(|label| definition(rows, label))
                .last()?;
            return Some((owner, &hit["span"]));
        }
        Some((id, &hit["span"]))
    }
}

fn missing(issue: &Value) -> Option<String> {
    if issue["code"] != "UNKNOWN" && issue["severity"] != "unknown" {
        return None;
    }
    let why = issue["reason"].as_str().unwrap_or("UNKNOWN");
    let need = match why {
        "UNSUPPORTED_SIGNATURE" | "TRAIT_BINDING" | "METHOD_BINDING" => {
            "a supported signature and a uniquely bound implementation"
        }
        "MISSING_CONTRACT" | "UNMODELED_EXTERNAL" => {
            "a verified contract covering the called operation"
        }
        "UNPROVEN_GROWTH" | "UNPROVEN_REACHABILITY" => {
            "a reachability proof within the supported numeric domain"
        }
        _ => "a verified model for the unresolved operation",
    };
    Some(format!("{why}: requires {need}"))
}

pub(super) fn diagnostics(data: &Value, root: &Path, utf8: bool) -> BTreeMap<String, Vec<Value>> {
    let mut view = View::new(root, &data["pins"], utf8);
    let mut out = BTreeMap::<String, Vec<Value>>::new();
    if let Some(roots) = data["report"]["roots"].as_object() {
        for (id, row) in roots {
            let Some(loc) = view.at(&data["database"]["symbols"][id]["span"]) else {
                continue;
            };
            let Some(uri) = loc["uri"].as_str() else {
                continue;
            };
            out.entry(uri.into()).or_default().push(json!({
                "source":"Core S","code":row["evidence"],"severity":3,"range":loc["range"],
                "message":format!("{id} {}",row["grade"].as_str().unwrap_or("UNKNOWN (U)")),
                "data":{"symbol":id,"receipt":row}
            }));
        }
    }
    for d in data["report"]["diagnostics"]
        .as_array()
        .into_iter()
        .flatten()
    {
        if d["severity"] == "warning" {
            continue;
        }
        let Some(loc) = view.at(&d["span"]) else {
            continue;
        };
        let Some(uri) = loc["uri"].as_str() else {
            continue;
        };
        let gap = missing(d);
        let reason = gap
            .as_deref()
            .or_else(|| d["reason"].as_str())
            .unwrap_or("UNKNOWN");
        let trace = d["path"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>()
            .join(" -> ");
        let code = d["code"].as_str().unwrap_or("UNKNOWN");
        let message = if trace.is_empty() {
            format!("{code}: {reason}")
        } else {
            format!("{code}: {reason}\n{trace}")
        };
        out.entry(uri.into()).or_default().push(json!({
            "source":"Core S","code":code,"severity":if gap.is_some(){2}else{1},
            "range":loc["range"],"message":message,
            "data":{"symbol":d["symbol"],"reason":d["reason"],"path":d["path"],"missing":gap}
        }));
    }
    out
}

// Engine traces append branch facts after the actual stack. An instantiated
// label names a particular call, but the destination is its base definition.
fn definition<'a>(rows: &Rows, label: &'a str) -> Option<&'a str> {
    if rows.contains_key(label) {
        return Some(label);
    }
    let (id, ty) = label.split_once("::<")?;
    (ty.ends_with('>') && rows.contains_key(id)).then_some(id)
}
fn stack<'a>(rows: &'a Rows, issue: &'a Value) -> impl Iterator<Item = &'a str> {
    issue["path"]
        .as_array()
        .into_iter()
        .flatten()
        .map_while(Value::as_str)
        .take_while(|name| {
            definition(rows, name).is_some()
                || (name.contains("::") && !name.contains([' ', '=']))
                || name.starts_with('@')
        })
}

fn first<'a>(rows: &Rows, issues: &'a [Value], id: &str) -> Option<&'a Value> {
    issues
        .iter()
        .filter(|d| d["source"] == "core" && d["symbol"] == id)
        .min_by_key(|d| (d["code"] == "UNKNOWN", stack(rows, d).count()))
}

fn witness(view: &mut View<'_>, rows: &Rows, d: &Value) -> Value {
    let mut hops = Vec::new();
    let mut known = true;
    for label in stack(rows, d) {
        let node = if let Some(id) = definition(rows, label) {
            view.point(label, &rows[id]["span"])
        } else if label.starts_with("::std::") && d["code"] != "UNKNOWN" {
            // A modeled primitive has a call site but no local definition.
            view.point(label, &d["span"])
        } else {
            json!({"symbol":label,"reason":"UNRESOLVED_EDGE"})
        };
        known &= node["location"].is_object();
        hops.push(node);
        if !known {
            break;
        }
    }
    let site = view.at(&d["span"]);
    let complete = known && !hops.is_empty() && site.is_some() && missing(d).is_none();
    json!({"symbol":d["symbol"],"code":d["code"],"reason":d["reason"],"path":d["path"],
           "hops":hops,"site":site,"complete":complete,"missing":missing(d)})
}

// Compute a reverse view from that publication only. Do not route a witness
// through a syntactically shorter edge that never occurred on its path.
fn impact(view: &mut View<'_>, rows: &Rows, issues: &[Value], id: &str) -> Value {
    let mut reverse = BTreeMap::<&str, BTreeSet<&str>>::new();
    let mut gaps = BTreeMap::new();
    for (caller, row) in rows {
        if row["opaque"] == true || !row["calls"].is_array() {
            gaps.insert(caller.as_str(), "OPAQUE_EDGES");
        }
        for target in row["calls"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            if let Some(callee) = definition(rows, target) {
                reverse.entry(callee).or_default().insert(caller);
            } else {
                gaps.insert(caller, "UNRESOLVED_EDGE");
            }
        }
    }
    for issue in issues.iter().filter(|d| d["source"] == "core") {
        let mut prev = None;
        // A failing publication has no successful ledger. Only take the
        // observed prefix. In particular, dynamic dispatch has no next hop.
        for callee in stack(rows, issue).map_while(|label| definition(rows, label)) {
            if let Some(caller) = prev {
                reverse.entry(callee).or_default().insert(caller);
            }
            prev = Some(callee);
        }
        if issue["code"] == "UNKNOWN" {
            if let Some(root) = issue["symbol"]
                .as_str()
                .filter(|key| rows.contains_key(*key))
            {
                gaps.insert(root, issue["reason"].as_str().unwrap_or("UNKNOWN"));
            }
        }
    }
    let mut direct = reverse.get(id).cloned().unwrap_or_default();
    direct.remove(id);
    let mut all = direct.clone();
    let mut todo: Vec<_> = direct.iter().copied().collect();
    while let Some(to) = todo.pop() {
        for &caller in reverse.get(to).into_iter().flatten() {
            if caller != id && all.insert(caller) {
                todo.push(caller);
            }
        }
    }
    // A declaration without a verified context may still have opaque
    // method calls. Do not infer that it is independent.
    for (key, row) in rows {
        if key != id && !all.contains(key.as_str()) && row["evidence"] == "unverified" {
            gaps.entry(key).or_insert("UNVERIFIED_BODY");
        }
    }
    let mut node = |k: &&str| view.point(k, &rows[*k]["span"]);
    let direct_nodes: Vec<_> = direct.iter().map(&mut node).collect();
    let transitive: Vec<_> = all.difference(&direct).map(&mut node).collect();
    let uncovered: Vec<_> = gaps
        .into_iter()
        .map(|(name, why)| {
            let mut item = node(&name);
            item["reason"] = json!(why);
            item
        })
        .collect();
    let complete = uncovered.is_empty()
        && direct_nodes
            .iter()
            .chain(&transitive)
            .all(|p| p["location"].is_object());
    json!({"symbol":id,"direct":direct_nodes,"transitive":transitive,"uncovered":uncovered,"complete":complete})
}

pub(super) fn lookup(
    data: &Value,
    root: &Path,
    utf8: bool,
    method: &str,
    params: &Value,
) -> Option<Value> {
    let report = &data["report"];
    let issues = report["diagnostics"].as_array()?;
    let rows = data["database"]["symbols"].as_object()?;
    let mut view = View::new(root, &data["pins"], utf8);
    let (id, at) = view.select(rows, issues, method, params)?;
    let issue = first(rows, issues, id);
    match method {
        "core/witness" => Some(witness(&mut view, rows, issue?)),
        "core/impact" => {
            let mut result = impact(&mut view, rows, issues, id);
            if report["roots"].is_object() {
                let roots = serde_json::from_value(report["roots"].clone()).ok()?;
                result["receipt"] = crate::evidence::impact(id, &data["database"], &roots)?;
            }
            Some(result)
        }
        "textDocument/hover" => {
            let loc = view.at(at)?;
            let row = &rows[id];
            if let Some(receipt) = report["roots"].get(id) {
                let value = format!(
                    "{}\n{} ({})\n{}",
                    id,
                    receipt["grade"].as_str()?,
                    report["rules"].as_str()?,
                    receipt
                );
                return Some(
                    json!({"contents":{"kind":"plaintext","value":value},"range":loc["range"]}),
                );
            }
            let evidence = issue
                .and_then(|d| d["code"].as_str())
                .or_else(|| row["evidence"].as_str())
                .unwrap_or("unverified");
            let scope = match evidence {
                "verified" => "this declared root under the current frozen build",
                "contextual" => "visited contexts only, no independent guarantee",
                _ => "no successful standalone proof",
            };
            let rules = report["rules"].as_str()?;
            let declared = &row["declared"];
            let contract = if declared.is_null() {
                "none".into()
            } else {
                declared.to_string()
            };
            let value = format!(
                "{id}\nContract: {contract}\nEvidence: L1 {evidence} ({rules})\nScope: {scope}"
            );
            Some(json!({"contents":{"kind":"plaintext","value":value},"range":loc["range"]}))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefer_observed_shortest_violation_over_incomplete_prefix() {
        let symbols = json!({"p::a":{},"p::b":{}});
        let issues = [
            json!({"source":"core","symbol":"p::a","code":"UNKNOWN","path":["p::a"]}),
            json!({"source":"core","symbol":"p::a","code":"PANIC","path":["p::a","p::b::<u8>","::std::boxed::Box::new"]}),
            json!({"source":"core","symbol":"p::a","code":"ALLOC","path":["p::a","::std::vec::Vec::push","growth len=0","more facts"]}),
        ];
        let rows = symbols.as_object().unwrap();
        assert_eq!(first(rows, &issues, "p::a"), Some(&issues[2]));
        assert_eq!(stack(rows, &issues[2]).count(), 2);
        assert_eq!(definition(rows, "p::b::<u8>"), Some("p::b"));
        assert_eq!(definition(rows, "q::b::<u8>"), None);
        assert!(missing(&issues[0]).is_some());
    }

    #[test]
    fn do_not_guess_ambiguous_symbols_or_link_across_unknown_edges() {
        let data = json!({
            "report":{"diagnostics":[{"source":"core","code":"UNKNOWN","reason":"METHOD_BINDING","symbol":"p::a","path":["p::a","p::b"]}]},
            "database":{"symbols":{
                "p::a":{"calls":["p::b"]},"p::b":{"calls":[]},
                "p::c":{"calls":["p::a"]},"p::x":{"calls":[],"opaque":true},"q::x":{"calls":[]}
            }}
        });
        let query = |method: &str, id: &str| {
            lookup(&data, Path::new(""), false, method, &json!({"symbol":id}))
        };
        assert!(query("core/impact", "x").is_none());
        let reach = query("core/impact", "b").unwrap();
        assert_eq!(reach["direct"][0]["symbol"], "p::a");
        assert_eq!(reach["transitive"][0]["symbol"], "p::c");
        assert_eq!(reach["complete"], false);
        assert_eq!(reach["uncovered"][0]["reason"], "METHOD_BINDING");
        assert!(query("core/impact", "p::x").unwrap()["direct"]
            .as_array()
            .unwrap()
            .is_empty());
        let path = query("core/witness", "p::a").unwrap();
        assert_eq!(path["complete"], false);
        assert_eq!(path["hops"][0]["reason"], "UNRESOLVED_LOCATION");
        assert!(path["hops"][0].get("location").is_none());
    }
}
