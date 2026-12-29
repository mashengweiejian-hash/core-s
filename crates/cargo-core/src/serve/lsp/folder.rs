use super::{allowed, inputs, location, project, Peer};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::{Path, PathBuf},
    sync::atomic::AtomicBool,
    time::{Duration, Instant},
};

struct Doc {
    version: u64,
    text: String,
    dirty: bool,
    lost: bool,
}

pub(super) struct Folder {
    pub(super) root: PathBuf,
    pub(super) uri: String,
    pub(super) challenge: Option<String>,
    pub(super) key: Option<String>,
    docs: BTreeMap<PathBuf, Doc>,
    pub(super) unresolved: BTreeSet<String>,
    displayed: BTreeSet<String>,
    // Opaque client-side edit fence. It can only restrict display, never
    // grant permission, identify a proof or affect a cache key.
    client_revision: Option<u64>,
    generation: u64,
    due: Option<Instant>,
    checking: bool,
    poll: Option<Instant>,
}

impl Folder {
    pub(super) fn new(root: PathBuf, uri: String) -> Self {
        Self {
            root,
            uri,
            challenge: None,
            key: None,
            docs: BTreeMap::new(),
            unresolved: BTreeSet::new(),
            displayed: BTreeSet::new(),
            generation: 0,
            client_revision: None,
            due: None,
            checking: false,
            poll: None,
        }
    }

    fn versions(&self) -> Value {
        Value::Object(
            self.docs
                .iter()
                .filter_map(|(p, d)| {
                    Some((
                        p.strip_prefix(&self.root)
                            .ok()?
                            .to_str()?
                            .replace('\\', "/"),
                        json!(d.version),
                    ))
                })
                .collect(),
        )
    }

    fn bind(&self, peer: &Peer, body: &mut Value) {
        if let Some(ws) = self.key.as_ref().and_then(|k| peer.session.spaces.get(k)) {
            if let Some(library) = ws.scope.get("library") {
                body["library"] = library.clone();
            }
            if matches!(ws.scope["rules"].as_str(), Some("v0.8" | "v1.0")) {
                body["rules"] = ws.scope["rules"].clone();
            }
            if super::super::receipts(&ws.scope) && !body["snapshot"].is_null() {
                if let Some(data) = self.view(peer) {
                    body["coverage"] = data["report"]["coverage"].clone();
                    body["display_target"] = ws.scope["display_target"].clone();
                    body["workspace_status"] = data["report"]["workspace_status"].clone();
                }
            }
            if let Some(t) = ws.scope.get("target") {
                body["target"] = t.clone();
                if !body["snapshot"].is_null() {
                    if let Some(view) = &ws.current {
                        body["platform"] = view.data["report"]["platform"].clone();
                    }
                }
            }
        }
    }

    fn status(
        &self,
        peer: &mut Peer,
        status: &str,
        snapshot: Value,
        reasons: Value,
    ) -> io::Result<()> {
        let mut body = json!({"uri":self.uri,"generation":self.generation,"epoch":peer.session.epoch,
            "status":status,"snapshot":snapshot,"versions":self.versions(),"reasons":reasons});
        if let Some(revision) = self.client_revision {
            body["coreRevision"] = json!(revision);
        }
        self.bind(peer, &mut body);
        peer.notify("core/status", body)
    }

    fn diagnostics(&self, peer: &mut Peer, uri: &str, list: Vec<Value>) -> io::Result<()> {
        let snapshot = self
            .key
            .as_ref()
            .and_then(|key| peer.session.spaces.get(key))
            .and_then(|ws| ws.current.as_ref())
            .map(|v| &v.data["report"]["snapshot"]);
        let mut body = json!({"uri":uri,"diagnostics":list,"core":{"epoch":peer.session.epoch,
            "generation":self.generation,"snapshot":snapshot,"root":self.uri}});
        if let Some(d) = location::path(uri).and_then(|p| self.docs.get(&p)) {
            body["version"] = json!(d.version)
        }
        self.bind(peer, &mut body["core"]);
        peer.notify("textDocument/publishDiagnostics", body)
    }

    fn clear(&mut self, peer: &mut Peer) -> io::Result<()> {
        self.generation = peer.next();
        self.due = None;
        self.checking = false;
        self.poll = None;
        for uri in std::mem::take(&mut self.displayed) {
            self.diagnostics(peer, &uri, vec![])?;
        }
        Ok(())
    }

    pub(super) fn restrict(&mut self, peer: &mut Peer) -> io::Result<()> {
        self.challenge = None;
        if let Some(key) = self.key.take() {
            let scope = peer.session.spaces[&key].scope.clone();
            let _ = peer.session.dispatch("close", &json!({"scope":scope}), "");
        }
        self.clear(peer)?;
        self.status(peer, "RESTRICTED", Value::Null, json!([]))
    }

    pub(super) fn grant(
        &mut self,
        peer: &mut Peer,
        rules: Option<&str>,
        target: Option<&str>,
        receipts: bool,
        library: Option<&Value>,
    ) -> io::Result<()> {
        self.challenge = None;
        if allowed(&self.root, rules == Some("v1.0")) {
            let mut params = json!({"root":self.root,"trusted":true});
            if let Some(v) = library {
                params["library"] = v.clone();
            }
            if let Some(rule) = rules {
                params["rules"] = json!(rule);
            }
            if let Some(t) = target {
                params["target"] = json!(t);
            }
            if receipts {
                params["evidence"] = json!("core.agent.v3");
                params["display_target"] = json!(target.unwrap_or("host"));
            }
            if let Ok(open) = peer.session.open(&params) {
                let key = open["scope"]["workspace"].as_str().unwrap().to_owned();
                peer.session.spaces.get_mut(&key).unwrap().scope["editor"] = json!(true);
                self.key = Some(key);
                return self.invalidate(peer, "STALE", false);
            }
        }
        self.restrict(peer)
    }

    pub(super) fn invalidate(
        &mut self,
        peer: &mut Peer,
        state: &str,
        saved: bool,
    ) -> io::Result<()> {
        let Some(key) = &self.key else {
            return self.restrict_keeping_challenge(peer);
        };
        let p = json!({"scope":peer.session.spaces[key].scope,"documents":self.versions(),"saved":saved});
        if peer.session.dispatch("invalidate", &p, "").is_err() {
            return self.restrict(peer);
        }
        self.clear(peer)?;
        if saved {
            self.due = Some(Instant::now() + Duration::from_millis(120))
        }
        self.status(peer, state, Value::Null, json!([]))
    }

    fn restrict_keeping_challenge(&mut self, peer: &mut Peer) -> io::Result<()> {
        self.clear(peer)?;
        self.status(peer, "RESTRICTED", Value::Null, json!([]))
    }

    fn matches_disk(&self) -> bool {
        self.unresolved.is_empty()
            && self.docs.iter().all(|(path, d)| {
                !d.dirty
                    && !d.lost
                    && location::safe(path)
                    && fs::read(path).is_ok_and(|v| v == d.text.as_bytes())
            })
    }

    pub(super) fn document(
        &mut self,
        peer: &mut Peer,
        path: PathBuf,
        method: &str,
        p: &Value,
    ) -> io::Result<()> {
        self.client_revision = p["coreRevision"].as_u64();
        let id = &p["textDocument"];
        if method == "textDocument/didClose" {
            self.unresolved.remove(id["uri"].as_str().unwrap_or(""));
            self.docs.remove(&path);
            return self.invalidate(peer, "STALE", false);
        }
        if self.key.is_some() && !location::safe(&path) {
            self.unresolved
                .insert(id["uri"].as_str().unwrap_or("").to_owned());
            return self.restrict(peer);
        }
        let version = id["version"].as_u64().filter(|v| *v <= i32::MAX as u64);
        if method == "textDocument/didOpen" && !self.docs.contains_key(&path) {
            let (Some(version), Some(text)) = (version, id["text"].as_str()) else {
                return self.restrict(peer);
            };
            let dirty = self.key.is_some() && !fs::read(&path).is_ok_and(|v| v == text.as_bytes());
            self.docs.insert(
                path,
                Doc {
                    version,
                    text: text.into(),
                    dirty,
                    lost: false,
                },
            );
            let state = if self.key.is_some() && self.matches_disk() {
                "STALE"
            } else {
                "DRAFT"
            };
            return self.invalidate(peer, state, false);
        }
        let Some(d) = self.docs.get_mut(&path) else {
            self.unresolved
                .insert(id["uri"].as_str().unwrap_or("").to_owned());
            return self.restrict(peer);
        };
        if method == "textDocument/didChange" {
            if let (Some(v), Some([change])) =
                (version, p["contentChanges"].as_array().map(Vec::as_slice))
            {
                if v > d.version
                    && change.get("range").is_none()
                    && change["text"].is_string()
                    && !d.lost
                {
                    d.version = v;
                    d.text = change["text"].as_str().unwrap().into();
                    d.dirty = true;
                    return self.invalidate(peer, "DRAFT", false);
                }
            }
        } else if method == "textDocument/didSave"
            && !d.lost
            && (id.get("version").is_none() || version == Some(d.version))
        {
            d.dirty = p
                .get("text")
                .is_some_and(|x| x.as_str() != Some(d.text.as_str()));
            // A failed save remains a draft even if an external write later
            // happens to restore those bytes before some other document saves.
            d.dirty |= self.key.is_none() || !fs::read(&path).is_ok_and(|b| b == d.text.as_bytes());
            let saved = self.key.is_some() && self.matches_disk();
            return self.invalidate(peer, if saved { "STALE" } else { "DRAFT" }, saved);
        }
        // A replayed version or malformed delta breaks the document lineage.
        d.lost = true;
        self.invalidate(peer, "STALE", false)
    }

    fn view<'a>(&self, peer: &'a Peer) -> Option<&'a Value> {
        let ws = peer.session.spaces.get(self.key.as_ref()?)?;
        let view = ws.current.as_ref()?;
        let stop = AtomicBool::new(false);
        (ws.scope["documents"] == self.versions()
            && self.matches_disk()
            && inputs::fresh(&view.data["pins"], &stop)
            && inputs::stamp(&self.root, &stop).as_ref() == Ok(&view.stamp))
        .then_some(&view.data)
    }

    pub(super) fn tick(&mut self, peer: &mut Peer) -> io::Result<()> {
        let now = Instant::now();
        if self.poll.is_some_and(|t| t <= now) {
            if self.view(peer).is_none() {
                return self.invalidate(peer, "STALE", false);
            }
            self.poll = Some(now + Duration::from_secs(2));
        }
        if self.due.is_none_or(|t| t > now) {
            return Ok(());
        }
        self.due = None;
        let v10 = self
            .key
            .as_ref()
            .and_then(|key| peer.session.spaces.get(key))
            .is_some_and(|ws| ws.scope["rules"] == "v1.0");
        if !allowed(&self.root, v10) {
            return self.restrict(peer);
        }
        if !self.matches_disk() {
            return self.invalidate(peer, "STALE", false);
        }
        let ws = &peer.session.spaces[self.key.as_ref().unwrap()];
        let p = json!({"scope":ws.scope});
        if peer
            .session
            .dispatch("check", &p, &self.generation.to_string())
            .is_err()
        {
            return self.invalidate(peer, "ERROR", false);
        }
        self.checking = true;
        self.status(peer, "CHECKING", Value::Null, json!([]))
    }

    pub(super) fn finish(&mut self, peer: &mut Peer) -> io::Result<()> {
        if !self.checking {
            return Ok(());
        }
        let ws = &peer.session.spaces[self.key.as_ref().unwrap()];
        if ws.batch.is_some() || !ws.pending.is_empty() {
            return Ok(());
        }
        self.checking = false;
        if ws.current.is_none() {
            return self.invalidate(peer, "ERROR", false);
        }
        let Some(data) = self.view(peer) else {
            return self.invalidate(peer, "STALE", false);
        };
        let report = &data["report"];
        let rows = project::diagnostics(data, &self.root, peer.utf8);
        let status = report["status"].as_str().unwrap_or("ERROR").to_owned();
        let snapshot = report["snapshot"].clone();
        let reasons: Vec<_> = report["diagnostics"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|d| {
                let reason = d["reason"]
                    .as_str()
                    .filter(|s| {
                        s.len() <= 96
                            && s.bytes()
                                .all(|b| b.is_ascii_uppercase() || b == b'_' || b.is_ascii_digit())
                    })
                    .unwrap_or("UNLOCATED");
                json!({"code":d["code"],"reason":reason})
            })
            .collect();
        if self.view(peer).is_none() {
            return self.invalidate(peer, "STALE", false);
        }
        self.status(peer, &status, snapshot, json!(reasons))?;
        for (uri, list) in rows {
            self.diagnostics(peer, &uri, list)?;
            self.displayed.insert(uri);
        }
        self.poll = Some(Instant::now() + Duration::from_secs(2));
        Ok(())
    }

    pub(super) fn lookup(
        &mut self,
        peer: &mut Peer,
        path: &Path,
        method: &str,
        p: &Value,
    ) -> io::Result<super::Reply> {
        let hover = method == "textDocument/hover";
        let stale = if hover { Ok(Value::Null) } else { Err(-32801) };
        let Some(doc) = self.docs.get(path) else {
            return Ok(stale);
        };
        let id = &p["textDocument"];
        if (id.get("version").is_some() || !hover) && id["version"] != doc.version {
            return Ok(stale);
        }
        let Some(data) = self.view(peer) else {
            if self.poll.is_some() {
                self.invalidate(peer, "STALE", false)?
            }
            return Ok(stale);
        };
        if (!hover || p.get("generation").is_some()) && p["generation"] != self.generation
            || (!hover || p.get("snapshot").is_some())
                && p["snapshot"] != data["report"]["snapshot"]
            || (!hover || p.get("epoch").is_some()) && p["epoch"] != peer.session.epoch
        {
            return Ok(stale);
        }
        let mut answer = project::lookup(data, &self.root, peer.utf8, method, p);
        if self.view(peer).is_none() {
            self.invalidate(peer, "STALE", false)?;
            return Ok(stale);
        }
        if !hover {
            let Some(v) = answer.as_mut() else {
                return Ok(Err(-32803));
            };
            v["generation"] = json!(self.generation);
            v["epoch"] = json!(peer.session.epoch);
            v["snapshot"] = p["snapshot"].clone();
        }
        Ok(Ok(answer.unwrap_or(Value::Null)))
    }
}
