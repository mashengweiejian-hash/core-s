//! core.session.v1. One owner linearizes revocation, subscription changes
//! and publication. Only disposable workers hold a cache lease or run Cargo.
fn receipts(p: &Value) -> bool {
    // Boundary evidence still needs explicit rule and display authorization.
    matches!(p["rules"].as_str(), Some("v0.8" | "v1.0"))
        && p["evidence"] == "core.agent.v3"
        && p["display_target"] == p["target"].as_str().unwrap_or("host")
}

fn valid_target(rule: &str, target: &Value) -> bool {
    core_engine::Rules::parse(rule)
        .is_some_and(|r| target.as_str().is_some_and(|t| r.bare_target(t)))
}

// A single explicit library selection. Replacing it requires a fresh grant.
fn library(v: &Value) -> Option<(String, Vec<String>)> {
    fn name(s: &str) -> bool {
        !s.is_empty()
            && !s.starts_with('-')
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    }
    if !fields(v, &["package", "lib", "features"]) || v["lib"] != true {
        return None;
    }
    let pkg = v["package"].as_str().filter(|s| name(s))?;
    let mut args = Vec::new();
    if let Some(features) = v.get("features") {
        let flags = features.as_str()?;
        if !flags.split(',').all(name) {
            return None;
        }
        args.extend(["--features".to_string(), flags.to_owned()]);
    }
    Some((pkg.into(), args))
}

pub(crate) mod inputs;
pub(crate) mod lsp;
mod process;
mod wire;
pub(crate) mod worker;

use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, VecDeque},
    hash::{BuildHasher, RandomState},
    io::{self, Write},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{self, SyncSender},
        Arc,
    },
    thread::{self, JoinHandle},
};
use wire::*;

const LIMIT: usize = 8;

#[cfg(debug_assertions)]
pub(crate) fn barrier(phase: &str, cancel: Option<&AtomicBool>) {
    use std::{
        fs,
        time::{Duration, Instant},
    };
    let Some(dir) = std::env::var_os("CORE_SESSION_TEST_BARRIER").map(PathBuf::from) else {
        return;
    };
    let arm = dir.join("arm");
    if !dir.is_absolute() || fs::read_to_string(&arm).ok().as_deref().map(str::trim) != Some(phase)
    {
        return;
    }
    let Ok(mut hit) = fs::File::create_new(dir.join("hit")) else {
        return;
    };
    writeln!(hit, "{}", std::process::id()).unwrap();
    drop(hit);
    let now = Instant::now();
    while arm.exists() && !cancel.is_some_and(|v| v.load(Ordering::Acquire)) {
        assert!(now.elapsed() < Duration::from_secs(90));
        thread::sleep(Duration::from_millis(5))
    }
}
#[cfg(not(debug_assertions))]
pub(crate) fn barrier(_: &str, _: Option<&AtomicBool>) {}

struct Batch {
    ids: Vec<String>,
    stamp: String,
}
struct Driver {
    stop: Arc<AtomicBool>,
    handle: JoinHandle<()>,
}
struct Published {
    stamp: String,
    data: Value,
}
// Input scans share one ordered lane per root. Neither a large tree nor a
// lease held by a different process can hold up cancellation on the wire.
enum Op {
    Check(String),
    Lookup(String, String, Value),
    Publish(Reply),
}
struct Workspace {
    pending: VecDeque<Op>,
    scan: Option<Driver>,
    root: PathBuf,
    scope: Value,
    probes: Value,
    saved: bool,
    // At most one live cohort. During cancellation it waits for the retiring
    // driver to reap its tree. Overwritten generations never acquire a lease.
    batch: Option<Batch>,
    driver: Option<Driver>,
    current: Option<Published>,
    closed: bool,
}
impl Workspace {
    fn pump(&mut self, key: &str, tx: &SyncSender<Event>) {
        if self.scan.is_some() {
            return;
        }
        let Some(op) = self.pending.front() else {
            return;
        };
        let pins = match op {
            Op::Publish(Ok(v)) => Some(v["pins"].clone()),
            Op::Lookup(..) => self.current.as_ref().map(|v| v.data["pins"].clone()),
            _ => None,
        };
        let stop = Arc::new(AtomicBool::new(false));
        let token = stop.clone();
        let root = self.root.clone();
        let tx = tx.clone();
        let key = key.to_owned();
        let handle = thread::spawn(move || {
            let stamp = std::panic::catch_unwind(|| {
                barrier("admission", Some(&token));
                if let Some(pins) = pins {
                    if !inputs::fresh(&pins, &token) {
                        return Err(STALE);
                    }
                }
                inputs::stamp(&root, &token)
            })
            .unwrap_or(Err(FAILED));
            let _ = tx.send(Event::Scanned(key, stamp));
        });
        self.scan = Some(Driver { stop, handle });
    }

    fn lookup(&mut self, method: &str, p: &Value, stamp: Result<String, i32>) -> Reply {
        if !fields(p, &["scope", "snapshot", "symbol"]) {
            return Err(INVALID);
        }
        let name = p["symbol"]
            .as_str()
            .filter(|s| !s.is_empty() && !s.starts_with('-'))
            .ok_or(INVALID)?;
        let view = self.current.as_ref().ok_or(STALE)?;
        let data = &view.data;
        if (data["code"] != 0
            && !(receipts(&self.scope) && data["report"]["coverage"]["complete"] == true))
            || data["report"]["snapshot"] != p["snapshot"]
        {
            return Err(STALE);
        }
        let mut report = data["report"].clone();
        report["command"] = json!(method);
        let code = if method == "impact" && receipts(&self.scope) {
            let roots = serde_json::from_value(report["roots"].clone()).map_err(|_| FAILED)?;
            if let Some(value) = crate::evidence::impact(name, &data["database"], &roots) {
                report["result"] = value;
                report["status"] = json!("FOUND");
                0
            } else {
                report["status"] = json!("NOT_FOUND");
                2
            }
        } else {
            crate::agent::answer(
                &mut report,
                method,
                name,
                &data["database"],
                &data["change"],
            )
        };
        if code == 0 && receipts(&self.scope) {
            report["status"] = json!("FOUND");
        }
        if stamp.as_ref() != Ok(&view.stamp) || !inputs::display_fresh(&data["pins"]) {
            self.current = None;
            return Err(STALE);
        }
        Ok(json!({"scope":self.scope,"snapshot":p["snapshot"],"exit_code":code,"report":report}))
    }
}

#[derive(Default, serde::Serialize)]
struct Counters {
    executed: u64,
    merged: u64,
    cancelled: u64,
    rejected: u64,
    published: u64,
}

enum Event {
    Input(Reply),
    End(bool),
    Started(String),
    Done(String, Reply),
    Scanned(String, Result<String, i32>),
}

struct Service<W> {
    epoch: String,
    serial: u64,
    next: u64,
    spaces: BTreeMap<String, Workspace>,
    tx: SyncSender<Event>,
    out: W,
    stats: Counters,
    ending: bool,
}

fn drive(
    tx: &SyncSender<Event>,
    key: &str,
    scope: &Value,
    probes: &Value,
    stop: &AtomicBool,
) -> Reply {
    barrier("queued", Some(stop));
    if stop.load(Ordering::Acquire) {
        return Err(CANCEL);
    }
    tx.send(Event::Started(key.into())).map_err(|_| FAILED)?;
    let data = worker::run(scope, probes, stop)?;
    barrier("prepublish", Some(stop));
    Ok(data)
}

fn launch(tx: &SyncSender<Event>, key: &str, ws: &mut Workspace) {
    if ws.driver.is_some() || ws.batch.is_none() {
        return;
    }
    let stop = Arc::new(AtomicBool::new(false));
    let token = stop.clone();
    let scope = ws.scope.clone();
    let probes = ws.probes.clone();
    let tx = tx.clone();
    let key = key.to_owned();
    let handle = thread::spawn(move || {
        let outcome = std::panic::catch_unwind(|| drive(&tx, &key, &scope, &probes, &token))
            .unwrap_or(Err(FAILED));
        let _ = tx.send(Event::Done(key, outcome));
    });
    ws.driver = Some(Driver { stop, handle });
}

impl<W: Write> Service<W> {
    fn respond(&mut self, id: &Value, result: Reply) -> io::Result<()> {
        if result.is_err() {
            self.stats.rejected += 1
        }
        send(&mut self.out, id, result)
    }

    fn input(&mut self, request: Reply) -> io::Result<()> {
        let v = match request {
            Err(code) => return self.respond(&Value::Null, Err(code)),
            Ok(v) => v,
        };
        let p = &v["params"];
        let id = &v["id"];
        if !fields(&v, &["jsonrpc", "id", "method", "params"])
            || v["jsonrpc"] != "2.0"
            || !v["method"].is_string()
            || !p.is_object()
        {
            return self.respond(&Value::Null, Err(-32600));
        }
        let method = v["method"].as_str().unwrap();
        if self.epoch.is_empty() {
            if id != 0 || method != "initialize" {
                return self.respond(&Value::Null, Err(-32600));
            }
            if *p != json!({"protocol":VERSION}) {
                return self.respond(id, Err(INVALID));
            }
            let seed = (std::process::id(), std::time::SystemTime::now());
            self.epoch = format!(
                "{:016x}{:016x}",
                RandomState::new().hash_one(seed),
                RandomState::new().hash_one(seed)
            );
            return self.respond(
                id,
                Ok(json!({"protocol":VERSION,"epoch":self.epoch,
                "limits":{"frame":MAX,"workspaces":LIMIT,"subscribers":LIMIT}})),
            );
        }
        let Some((epoch, n)) = id.as_str().and_then(|s| s.split_once(':')) else {
            return self.respond(&Value::Null, Err(-32600));
        };
        let seq = n.parse::<u64>().unwrap_or(0);
        if epoch != self.epoch || seq <= self.serial || n != seq.to_string() {
            return self.respond(&Value::Null, Err(-32600));
        }
        self.serial = seq;
        match self.dispatch(method, p, id.as_str().unwrap()) {
            Ok(None) => Ok(()),
            result => self.respond(id, result.map(Option::unwrap)),
        }
    }

    fn open(&mut self, p: &Value) -> Reply {
        if !fields(
            p,
            &[
                "root",
                "rules",
                "build",
                "trusted",
                "policy",
                "target",
                "evidence",
                "display_target",
                "library",
            ],
        ) {
            return Err(INVALID);
        }
        if p["trusted"] != true
            || p.get("policy").is_some_and(|v| v != "local")
            || p.get("build").is_some_and(|v| v != "workspace")
        {
            return Err(DENIED);
        }
        if (p.get("evidence").is_some() || p.get("display_target").is_some()) && !receipts(p) {
            return Err(DENIED);
        }
        let rule = match p.get("rules") {
            None => core_engine::Rules::default().name(),
            Some(r) => r.as_str().ok_or(INVALID)?,
        };
        core_engine::Rules::parse(rule).ok_or(INVALID)?;
        if p.get("library").is_some_and(|v| {
            rule != "v1.0" || !receipts(p) || p.get("target").is_none() || library(v).is_none()
        }) {
            return Err(INVALID);
        }
        if p.get("target").is_some() && !valid_target(rule, &p["target"]) {
            return Err(INVALID);
        }
        let root = Path::new(p["root"].as_str().ok_or(INVALID)?);
        if !inputs::root_ok(root)
            || self
                .spaces
                .values()
                .any(|other| inputs::overlaps(&other.root, root))
        {
            return Err(DENIED);
        }
        if self.spaces.len() >= LIMIT {
            return Err(BUSY);
        }
        self.next += 1;
        let key = format!("{}-w{}", self.epoch, self.next);
        let mut scope = json!({"epoch":self.epoch,"workspace":key,"root":root,"policy":"local","trusted":true,
            "rules":rule,"build":"workspace","generation":0,"documents":{}});
        if let Some(v) = p.get("library") {
            scope["library"] = v.clone();
        }
        if let Some(t) = p.get("target") {
            scope["target"] = t.clone();
        }
        if receipts(p) {
            scope["evidence"] = p["evidence"].clone();
            scope["display_target"] = p["display_target"].clone();
        }
        self.spaces.insert(
            key,
            Workspace {
                root: root.into(),
                scope: scope.clone(),
                probes: Value::Null,
                saved: true,
                batch: None,
                driver: None,
                scan: None,
                pending: VecDeque::new(),
                current: None,
                closed: false,
            },
        );
        Ok(json!({"scope":scope,"status":"STALE"}))
    }

    fn dispatch(&mut self, method: &str, p: &Value, id: &str) -> Result<Option<Value>, i32> {
        match method {
            "shutdown" => {
                if !fields(p, &[]) {
                    return Err(INVALID);
                }
                self.ending = true;
                for ws in self.spaces.values_mut() {
                    revoke(&mut self.out, &mut self.stats, ws, None, CANCEL)?;
                }
                return Ok(Some(json!({"status":"STALE","counters":self.stats})));
            }
            "open" => return self.open(p).map(Some),
            "check" | "invalidate" | "query" | "impact" | "cancel" | "close" => {}
            _ => return Err(-32601),
        }
        let key = p["scope"]["workspace"].as_str().ok_or(INVALID)?;
        let ws = self.spaces.get_mut(key).ok_or(STALE)?;
        if ws.closed || ws.scope != p["scope"] {
            return Err(STALE);
        }
        match method {
            "check" => {
                if !fields(p, &["scope"]) {
                    return Err(INVALID);
                }
                if !ws.saved {
                    return Err(STALE);
                }
                ws.current = None;
                let count = ws
                    .pending
                    .iter()
                    .filter(|v| matches!(v, Op::Check(_)))
                    .count()
                    + ws.batch.as_ref().map_or(0, |v| v.ids.len());
                if count >= LIMIT {
                    return Err(BUSY);
                }
                ws.pending.push_back(Op::Check(id.into()));
                ws.pump(key, &self.tx);
                return Ok(None);
            }
            "query" | "impact" => {
                if ws.current.is_none() {
                    return Err(STALE);
                }
                if ws.pending.len() >= LIMIT {
                    return Err(BUSY);
                }
                ws.pending
                    .push_back(Op::Lookup(id.into(), method.into(), p.clone()));
                ws.pump(key, &self.tx);
                return Ok(None);
            }
            "invalidate" => {
                if !fields(p, &["scope", "saved", "documents", "target"])
                    || (p.get("target").is_some()
                        && !valid_target(ws.scope["rules"].as_str().unwrap_or(""), &p["target"]))
                {
                    return Err(INVALID);
                }
                let saved = p["saved"].as_bool().ok_or(INVALID)?;
                let docs = p["documents"].as_object().ok_or(INVALID)?;
                if docs.iter().any(|(path, n)| {
                    path.split('/').any(|s| matches!(s, "" | "." | ".."))
                        || path.contains(['\\', '\0', ':'])
                        || !n.is_u64()
                }) {
                    return Err(INVALID);
                }
                revoke(&mut self.out, &mut self.stats, ws, None, STALE)?;
                if let Some(target) = p.get("target") {
                    ws.scope["target"] = target.clone();
                    if ws.scope["evidence"] == "core.agent.v3" {
                        ws.scope["display_target"] = target.clone();
                    }
                    ws.probes = Value::Null;
                }
                ws.saved = saved;
                ws.scope["generation"] = json!(ws.scope["generation"].as_u64().unwrap() + 1);
                ws.scope["documents"] = p["documents"].clone();
                return Ok(Some(json!({"scope":ws.scope,"status":"STALE"})));
            }
            "cancel" => {
                if !fields(p, &["scope", "request"]) {
                    return Err(INVALID);
                }
                let which = p
                    .get("request")
                    .map(|r| r.as_str().ok_or(INVALID))
                    .transpose()?;
                revoke(&mut self.out, &mut self.stats, ws, which, CANCEL)?;
            }
            "close" => {
                if !fields(p, &["scope"]) {
                    return Err(INVALID);
                }
                revoke(&mut self.out, &mut self.stats, ws, None, CANCEL)?;
                ws.closed = true;
                if ws.driver.is_none() && ws.scan.is_none() {
                    self.spaces.remove(key);
                }
            }
            _ => unreachable!(),
        }
        Ok(Some(json!({"status":"STALE"})))
    }

    fn done(&mut self, key: String, result: Reply) {
        let ws = self.spaces.get_mut(&key).unwrap();
        let worker = ws.driver.take().unwrap();
        let _ = worker.handle.join();
        if ws.closed {
            if ws.scan.is_none() {
                self.spaces.remove(&key);
            }
        } else if worker.stop.load(Ordering::Acquire) {
            launch(&self.tx, &key, ws);
        } else {
            ws.pending.push_back(Op::Publish(result));
            ws.pump(&key, &self.tx);
        }
    }

    fn scanned(&mut self, key: String, stamp: Result<String, i32>) -> io::Result<()> {
        let ws = self.spaces.get_mut(&key).unwrap();
        let stamp = if inputs::same_image() {
            stamp
        } else {
            Err(STALE)
        };
        let scan = ws.scan.take().unwrap();
        let _ = scan.handle.join();
        if ws.closed {
            if ws.driver.is_none() {
                self.spaces.remove(&key);
            }
            return Ok(());
        }
        if !scan.stop.load(Ordering::Acquire) {
            match ws.pending.pop_front().unwrap() {
                Op::Check(id) => {
                    let reply = if let Some(batch) = ws.batch.as_mut() {
                        if stamp.as_ref() != Ok(&batch.stamp) {
                            revoke(&mut self.out, &mut self.stats, ws, None, STALE)
                                .map_err(|_| io::ErrorKind::BrokenPipe)?;
                            Err(STALE)
                        } else {
                            batch.ids.push(id.clone());
                            self.stats.merged += 1;
                            Ok("MERGED")
                        }
                    } else {
                        stamp.map(|stamp| {
                            ws.current = None;
                            ws.batch = Some(Batch {
                                ids: vec![id.clone()],
                                stamp,
                            });
                            launch(&self.tx, &key, ws);
                            "QUEUED"
                        })
                    };
                    match reply {
                        Ok(phase) => state(&mut self.out, &id, &ws.scope, phase)?,
                        Err(code) => {
                            self.stats.rejected += 1;
                            send(&mut self.out, &json!(id), Err(code))?
                        }
                    }
                }
                Op::Lookup(id, method, p) => {
                    let result = ws.lookup(&method, &p, stamp);
                    if result.is_err() {
                        self.stats.rejected += 1
                    }
                    send(&mut self.out, &json!(id), result)?;
                }
                Op::Publish(result) => {
                    Self::publish(&mut self.out, &mut self.stats, ws, result, stamp)?
                }
            }
        }
        ws.pump(&key, &self.tx);
        Ok(())
    }

    fn publish(
        out: &mut W,
        stats: &mut Counters,
        ws: &mut Workspace,
        result: Reply,
        stamp: Result<String, i32>,
    ) -> io::Result<()> {
        // The driver cannot outlive its generation without stop being set.
        // Serialize the terminal frame only after the last input check.
        let batch = ws.batch.take().unwrap();
        let reply = result.and_then(|data| {
            if stamp.as_ref() != Ok(&batch.stamp) || !inputs::display_fresh(&data["pins"]) {
                return Err(STALE);
            }
            let mut body = json!({"report":data["report"],"scope":ws.scope,
                "snapshot":data["report"]["snapshot"],"exit_code":data["code"]});
            if crate::reuse::measuring() {
                body["measure"] = data["measure"].clone();
            }
            if body.to_string().len() > 15 * MAX {
                return Err(FAILED);
            }
            // Only the final, current-generation reply may refresh observations.
            ws.probes = data["observations"].clone();
            ws.current = Some(Published {
                stamp: batch.stamp,
                data,
            });
            Ok(body)
        });
        for id in batch.ids {
            if reply.is_ok() {
                stats.published += 1
            } else {
                stats.rejected += 1
            }
            send(out, &json!(id), reply.clone())?;
        }
        if ws.current.is_some() {
            barrier("postpublish", None)
        }
        Ok(())
    }
}

fn revoke(
    out: &mut impl Write,
    stats: &mut Counters,
    ws: &mut Workspace,
    id: Option<&str>,
    error: i32,
) -> Result<(), i32> {
    if let Some(want) = id {
        if let Some(pos) = ws
            .pending
            .iter()
            .position(|v| matches!(v,Op::Check(n) if n==want))
        {
            ws.pending.remove(pos);
            if pos == 0 {
                if let Some(scan) = &ws.scan {
                    scan.stop.store(true, Ordering::Release)
                }
            }
            stats.cancelled += 1;
            return send(out, &json!(want), Err(error)).map_err(|_| FAILED);
        }
        if !ws
            .batch
            .as_ref()
            .is_some_and(|b| b.ids.iter().any(|n| n == want))
        {
            return Err(STALE);
        }
    } else {
        if let Some(scan) = &ws.scan {
            scan.stop.store(true, Ordering::Release)
        }
        for op in ws.pending.drain(..) {
            match op {
                Op::Check(n) => {
                    stats.cancelled += 1;
                    send(out, &json!(n), Err(error)).map_err(|_| FAILED)?
                }
                Op::Lookup(n, ..) => {
                    stats.rejected += 1;
                    send(out, &json!(n), Err(STALE)).map_err(|_| FAILED)?
                }
                Op::Publish(_) => {}
            }
        }
    }
    ws.current = None;
    if let Some(mut batch) = ws.batch.take() {
        let (removed, keep): (Vec<_>, _) = batch
            .ids
            .into_iter()
            .partition(|s| id.is_none_or(|k| k == s));
        if keep.is_empty() {
            if let Some(pos) = ws.pending.iter().position(|v| matches!(v, Op::Publish(_))) {
                ws.pending.remove(pos);
                if pos == 0 {
                    if let Some(scan) = &ws.scan {
                        scan.stop.store(true, Ordering::Release)
                    }
                }
            }
            if let Some(driver) = &ws.driver {
                driver.stop.store(true, Ordering::Release)
            }
        } else {
            batch.ids = keep;
            ws.batch = Some(batch);
        }
        for name in removed {
            stats.cancelled += 1;
            send(out, &json!(name), Err(error)).map_err(|_| FAILED)?;
        }
    }
    Ok(())
}

fn reader<const LSP: bool>(tx: SyncSender<Event>) {
    let mut input = io::stdin().lock();
    loop {
        match read::<LSP>(&mut input) {
            Ok(Some(request)) => {
                if tx.send(Event::Input(request)).is_err() {
                    break;
                }
            }
            end => {
                let _ = tx.send(Event::End(end.is_ok()));
                break;
            }
        }
    }
}

pub(crate) fn run() -> ExitCode {
    if !inputs::same_image() {
        return ExitCode::from(3);
    }
    let (tx, rx) = mpsc::sync_channel(32);
    let mut service = Service::new(tx.clone(), io::stdout().lock());
    thread::spawn(move || reader::<false>(tx));
    let clean = loop {
        let sent = match rx.recv() {
            Ok(Event::Input(v)) => service.input(v),
            Ok(Event::End(eof)) => break eof,
            Ok(Event::Started(k)) => {
                service.stats.executed += 1;
                let ws = &service.spaces[&k];
                if ws.driver.as_ref().unwrap().stop.load(Ordering::Acquire) {
                    continue;
                }
                let batch = ws.batch.as_ref().unwrap();
                state(&mut service.out, &batch.ids[0], &ws.scope, "CHECKING")
            }
            Ok(Event::Done(k, r)) => {
                service.done(k, r);
                Ok(())
            }
            Ok(Event::Scanned(k, r)) => service.scanned(k, r),
            Err(_) => break false,
        };
        if sent.is_err() {
            break false;
        }
        if service.ending {
            break true;
        }
    };
    drop(rx);
    service.stop();
    if clean {
        ExitCode::SUCCESS
    } else {
        ExitCode::from(3)
    }
}

impl<W: Write> Service<W> {
    fn new(tx: SyncSender<Event>, out: W) -> Self {
        Self {
            out,
            tx,
            epoch: String::new(),
            serial: 0,
            next: 0,
            stats: Counters::default(),
            spaces: BTreeMap::new(),
            ending: false,
        }
    }
    fn stop(self) {
        for ws in self.spaces.values() {
            for d in ws.driver.iter().chain(ws.scan.iter()) {
                d.stop.store(true, Ordering::Release)
            }
        }
        for ws in self.spaces.into_values() {
            for d in ws.driver.into_iter().chain(ws.scan) {
                let _ = d.handle.join();
            }
        }
    }
}
