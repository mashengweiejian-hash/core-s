//! One actor owns both the editor documents and core.session.v1. The
//! session's current publication is the only evidence visible to this adapter.
mod folder;
mod guard;
mod location;
mod project;

use super::{
    inputs,
    wire::{self, fields, Reply, INVALID},
    Event, Service, LIMIT,
};
use folder::Folder;
pub(super) use guard::allowed;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap, io, path::Path, process::ExitCode, sync::mpsc, thread, time::Duration,
};

struct Peer {
    session: Service<io::Sink>,
    serial: u64,
    utf8: bool,
}
impl Peer {
    fn next(&mut self) -> u64 {
        self.serial += 1;
        self.serial
    }
    fn emit(&self, value: Value) -> io::Result<()> {
        wire::write(&mut io::stdout().lock(), &value)
    }
    fn notify(&self, method: &str, params: Value) -> io::Result<()> {
        self.emit(json!({"jsonrpc":"2.0","method":method,"params":params}))
    }
    fn reply(&self, id: &Value, result: Reply) -> io::Result<()> {
        wire::send(&mut io::stdout().lock(), id, result)
    }
}

struct Editor {
    peer: Peer,
    folders: BTreeMap<String, Folder>,
    startup: Option<Vec<String>>,
    receipts: bool,
}

fn uris(items: &Value) -> impl Iterator<Item = &str> {
    items
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|f| f["uri"].as_str())
}

impl Editor {
    fn ask(&mut self, uri: &str) -> io::Result<()> {
        let Some(f) = self.folders.get_mut(uri) else {
            return Ok(());
        };
        f.restrict(&mut self.peer)?;
        let root = f.root.clone();
        let mut overlap = false;
        for other in self.folders.values_mut() {
            if other.uri != uri && inputs::overlaps(&other.root, &root) {
                other.restrict(&mut self.peer)?;
                overlap = true;
            }
        }
        if overlap || !location::safe(&root) || !root.is_dir() {
            return Ok(());
        }
        let n = self.peer.next();
        let id = format!("trust-{}-{n}", self.peer.session.epoch);
        self.folders.get_mut(uri).unwrap().challenge = Some(id.clone());
        self.peer.emit(
            json!({"jsonrpc":"2.0","id":id,"method":"core/requestTrust","params":{"uri":uri}}),
        )
    }

    fn add(&mut self, uri: &str) -> io::Result<()> {
        if self.folders.contains_key(uri) {
            return Ok(());
        }
        if self.folders.len() >= LIMIT {
            // An untracked root could overlap an authorised one. Reconnect
            // with a bounded, complete set instead of silently ignoring it.
            return Err(io::ErrorKind::InvalidInput.into());
        }
        if let Some(path) = location::path(uri) {
            self.folders
                .insert(uri.into(), Folder::new(path, uri.into()));
            return self.ask(uri);
        }
        self.peer.notify(
            "core/status",
            json!({"uri":uri,"status":"RESTRICTED","generation":0,"snapshot":null}),
        )
    }

    fn authorize(&mut self, v: &Value) -> io::Result<()> {
        let Some(id) = v["id"].as_str() else {
            return Ok(());
        };
        let Some(folder) = self
            .folders
            .values_mut()
            .find(|f| f.challenge.as_deref() == Some(id))
        else {
            return Ok(());
        };
        // Only the reply to this server's outstanding, one-shot root challenge.
        if fields(v, &["jsonrpc", "id", "result"])
            && (v["result"] == json!({"uri":folder.uri,"trusted":true})
                || v["result"] == json!({"uri":folder.uri,"trusted":true,"rules":"v0.6"})
                || v["result"] == json!({"uri":folder.uri,"trusted":true,"rules":"v0.8"})
                || (fields(
                    &v["result"],
                    &[
                        "uri",
                        "trusted",
                        "rules",
                        "target",
                        "evidence",
                        "display_target",
                        "library",
                    ],
                ) && self.receipts
                    && super::receipts(&v["result"])
                    && v["result"]["uri"] == folder.uri
                    && v["result"]["trusted"] == true
                    && v["result"].get("target").is_none_or(|t| {
                        super::valid_target(v["result"]["rules"].as_str().unwrap_or(""), t)
                    }))
                || (fields(&v["result"], &["uri", "trusted", "rules", "target"])
                    && v["result"]["uri"] == folder.uri
                    && v["result"]["trusted"] == true
                    && v["result"]["rules"] == "v0.8"
                    && v["result"]["target"]
                        .as_str()
                        .is_some_and(crate::bare::supported)))
        {
            folder.grant(
                &mut self.peer,
                v["result"]["rules"].as_str(),
                v["result"]["target"].as_str(),
                super::receipts(&v["result"]),
                v["result"].get("library"),
            )
        } else {
            folder.restrict(&mut self.peer)
        }
    }

    fn initialize(&mut self, p: &Value, id: &Value) -> io::Result<()> {
        if self.startup.is_some() || !self.peer.session.epoch.is_empty() || !p.is_object() {
            return self.peer.reply(id, Err(INVALID));
        }
        self.peer
            .session
            .input(Ok(json!({"jsonrpc":"2.0","id":0,"method":"initialize",
            "params":{"protocol":wire::VERSION}})))?;
        let roots = if p["workspaceFolders"].is_array() {
            uris(&p["workspaceFolders"]).map(str::to_owned).collect()
        } else {
            p["rootUri"]
                .as_str()
                .map(str::to_owned)
                .into_iter()
                .collect()
        };
        self.startup = Some(roots);
        self.receipts = p["capabilities"]["experimental"]["core"]["receipts"] == "core.agent.v3";
        self.peer.utf8 = p["capabilities"]["general"]["positionEncodings"]
            .as_array()
            .and_then(|a| a.iter().find(|v| **v == "utf-8" || **v == "utf-16"))
            .is_some_and(|v| v == "utf-8");
        let encoding = if self.peer.utf8 { "utf-8" } else { "utf-16" };
        self.peer.reply(id,Ok(json!({"capabilities":{
            "positionEncoding":encoding,"textDocumentSync":{"openClose":true,"change":1,"save":{"includeText":true}},
            "hoverProvider":true,"workspace":{"workspaceFolders":{"supported":true,"changeNotifications":true}},
            "experimental":{"core":{"revision":true,"receipts":"core.agent.v3","rules":["v0.6","v0.8","v1.0"],"targets":["aarch64-unknown-none","x86_64-unknown-none","aarch64-unknown-none-softfloat"],"library":true,"trust":"core/requestTrust","status":"core/status","witness":"core/witness","impact":"core/impact"}}
        },"serverInfo":{"name":"Core S","version":env!("CARGO_PKG_VERSION")}})))
    }

    fn owner(&self, path: &Path) -> Option<&Folder> {
        self.folders
            .values()
            .filter(|f| path.starts_with(&f.root))
            .max_by_key(|f| f.root.components().count())
    }

    // The challenge response is exact. Withdrawal also accepts equivalent
    // spellings, e.g. a drive letter, percent encoding or trailing slash.
    fn withdraw_keys(&self, uri: &str) -> Vec<String> {
        let path = location::path(uri);
        self.folders
            .iter()
            .filter(|(k, f)| {
                k.as_str() == uri || path.as_ref().is_some_and(|p| {
                    p == &f.root
                        || matches!((p.canonicalize(),f.root.canonicalize()),(Ok(a),Ok(b)) if a==b)
                })
            })
            .map(|(k, _)| k.clone())
            .collect()
    }

    fn notice(&mut self, m: &str, p: &Value) -> io::Result<()> {
        let uri = p["uri"].as_str().unwrap_or("");
        match m {
            "core/revalidateTrust" => return self.ask(uri),
            "core/revokeTrust" | "core/cancel" => {
                for key in self.withdraw_keys(uri) {
                    let f = self.folders.get_mut(&key).unwrap();
                    if m == "core/revokeTrust" {
                        f.restrict(&mut self.peer)?
                    } else {
                        f.invalidate(&mut self.peer, "STALE", false)?
                    }
                }
            }
            "workspace/didChangeWorkspaceFolders" => {
                for uri in uris(&p["event"]["removed"]) {
                    for key in self.withdraw_keys(uri) {
                        self.folders
                            .remove(&key)
                            .unwrap()
                            .restrict(&mut self.peer)?;
                    }
                }
                for uri in uris(&p["event"]["added"]) {
                    self.add(uri)?
                }
            }
            "workspace/didChangeWatchedFiles"
            | "workspace/didRenameFiles"
            | "workspace/didDeleteFiles"
            | "workspace/didCreateFiles" => {
                let changed: Vec<_> = uris(&p["changes"])
                    .chain(uris(&p["files"]))
                    .chain(
                        p["files"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .flat_map(|v| [v["oldUri"].as_str(), v["newUri"].as_str()])
                            .flatten(),
                    )
                    .filter_map(location::path)
                    .collect();
                for f in self.folders.values_mut() {
                    if f.key.is_some()
                        && (changed.is_empty()
                            || changed
                                .iter()
                                .any(|path| path.starts_with(&f.root) || f.root.starts_with(path)))
                    {
                        f.invalidate(&mut self.peer, "STALE", false)?
                    }
                }
            }
            "textDocument/didOpen"
            | "textDocument/didChange"
            | "textDocument/didClose"
            | "textDocument/didSave" => {
                let path = p["textDocument"]["uri"].as_str().and_then(location::path);
                if let Some(path) = path {
                    if let Some(key) = self.owner(&path).map(|f| f.uri.clone()) {
                        return self.folders.get_mut(&key).unwrap().document(
                            &mut self.peer,
                            path,
                            m,
                            p,
                        );
                    }
                }
                // No root owns the edit. It might be an alias. Fail closed until
                // the client closes the ambiguous document or reconnects.
                let name = p["textDocument"]["uri"].as_str().unwrap_or("");
                for f in self.folders.values_mut() {
                    if m == "textDocument/didClose" {
                        f.unresolved.remove(name);
                    } else {
                        f.unresolved.insert(name.to_owned());
                    }
                    f.invalidate(&mut self.peer, "STALE", false)?;
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn request(&mut self, m: &str, p: &Value, id: &Value) -> io::Result<()> {
        let result = match m {
            "shutdown" => {
                for f in self.folders.values_mut() {
                    f.restrict(&mut self.peer)?
                }
                self.peer.session.ending = true;
                Ok(Value::Null)
            }
            "core/witness" | "core/impact" | "textDocument/hover" => {
                let path = p["textDocument"]["uri"].as_str().and_then(location::path);
                if let Some((path, key)) =
                    path.and_then(|s| self.owner(&s).map(|f| (s, f.uri.clone())))
                {
                    self.folders
                        .get_mut(&key)
                        .unwrap()
                        .lookup(&mut self.peer, &path, m, p)?
                } else if m == "textDocument/hover" {
                    Ok(Value::Null)
                } else {
                    Err(-32801)
                }
            }
            _ => Err(-32601),
        };
        self.peer.reply(id, result)
    }

    fn input(&mut self, v: Value) -> io::Result<()> {
        let id = &v["id"];
        if v["jsonrpc"] != "2.0" || v.get("id").is_some() && !id.is_string() && !id.is_i64() {
            return self.peer.reply(&Value::Null, Err(-32600));
        }
        let Some(m) = v["method"].as_str() else {
            return self.authorize(&v);
        };
        let p = &v["params"];
        if self.peer.session.ending {
            if !id.is_null() {
                self.peer.reply(id, Err(-32600))?
            }
            return Ok(());
        }
        if m == "initialize" && !id.is_null() {
            return self.initialize(p, id);
        }
        if id.is_null() && m == "initialized" {
            if let Some(roots) = self.startup.take() {
                for uri in roots {
                    self.add(&uri)?
                }
            }
            return Ok(());
        }
        if self.peer.session.epoch.is_empty() || self.startup.is_some() {
            if !id.is_null() {
                self.peer.reply(id, Err(-32002))?
            }
            return Ok(());
        }
        if id.is_null() {
            self.notice(m, p)
        } else {
            self.request(m, p, id)
        }
    }

    fn serve(&mut self, rx: &mpsc::Receiver<Event>) -> io::Result<bool> {
        loop {
            match rx.recv_timeout(Duration::from_millis(20)) {
                Ok(Event::Input(Ok(v))) if v["method"] == "exit" && v.get("id").is_none() => {
                    return Ok(self.peer.session.ending)
                }
                Ok(Event::Input(Ok(v))) => self.input(v)?,
                Ok(Event::Input(Err(code))) => self.peer.reply(&Value::Null, Err(code))?,
                Ok(Event::End(eof)) => return Ok(eof && self.peer.session.ending),
                Ok(Event::Done(k, r)) => self.peer.session.done(k, r),
                Ok(Event::Started(_)) => self.peer.session.stats.executed += 1,
                Ok(Event::Scanned(k, r)) => {
                    self.peer.session.scanned(k.clone(), r)?;
                    if let Some(f) = self
                        .folders
                        .values_mut()
                        .find(|f| f.key.as_ref() == Some(&k))
                    {
                        f.finish(&mut self.peer)?
                    }
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => return Ok(false),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
            for f in self.folders.values_mut() {
                f.tick(&mut self.peer)?
            }
        }
    }
}

pub(crate) fn run() -> ExitCode {
    if !inputs::same_image() {
        return ExitCode::from(3);
    }
    let (tx, rx) = mpsc::sync_channel(32);
    let mut editor = Editor {
        peer: Peer {
            session: Service::new(tx.clone(), io::sink()),
            serial: 0,
            utf8: false,
        },
        folders: BTreeMap::new(),
        startup: None,
        receipts: false,
    };
    thread::spawn(move || super::reader::<true>(tx));
    let ok = editor.serve(&rx).unwrap_or(false);
    drop(rx);
    editor.peer.session.stop();
    if ok {
        ExitCode::SUCCESS
    } else {
        ExitCode::from(1)
    }
}
