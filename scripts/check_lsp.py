"""Offline G3. Talk to the debug CLI directly, outside every workspace."""
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time

from check_session import gone
from e2e import ROOT, stage
from session_client import encode, frame, receive

COUNTS = Counter()
LATENCY = []


def accepts(state, msg):
    current = state.get(msg["core"]["root"], {})
    return ((current.get("status") in ("REJECT", "UNKNOWN") or
             (current.get("display_target") and current.get("status") in ("PASS", "CONDITIONAL"))) and
            all(msg["core"].get(k) == current.get(k) for k in ("epoch", "generation", "snapshot")))

FIX = ROOT / "crates/core-engine/tests/fixtures/capacity"
FINAL = {"PASS", "REJECT", "UNKNOWN", "CONDITIONAL", "ERROR"}
CHECK = "textDocument/publishDiagnostics"
STATUS = "core/status"
TRUST = "core/requestTrust"
NAV = "core/witness"
HOVER = "textDocument/hover"


def folder(root):
    return dict(uri=root.as_uri(), name=root.name)


def document(src, version):
    return dict(uri=src.as_uri(), version=version)


class Editor:
    def __init__(self, cwd, env, roots, encoding):
        self.encoding = encoding
        cli = shutil.which("cargo-core", path=env["PATH"])
        assert cli and Path(cli).is_absolute()
        self.p = subprocess.Popen([cli, "core", "lsp"], cwd=cwd, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.q = Queue()
        self.events, self.trust, self.state, self.diagnostics = [], {}, {}, {}
        self.reader = Thread(target=receive, args=(self.p.stdout, self.q), daemon=True)
        self.reader.start()
        self.roots = roots
        self.seq = 0
        self.start_save = {}
        self.saved_ns, self.started_ns = {}, {}

    def start(self, receipts=True):
        init = dict(processId=None, rootUri=None, workspaceFolders=list(map(folder, self.roots)),
                    capabilities=dict(general=dict(positionEncodings=[self.encoding]),
                                      experimental=dict(core=dict(receipts="core.agent.v3")),
                                      workspace=dict(workspaceFolders=True)),
                    initializationOptions=dict(trusted=True, policy="external", command="sentinel"))
        if not receipts:
            del init["capabilities"]["experimental"]
        caps = self.call("initialize", init)["capabilities"]
        assert caps["hoverProvider"] and caps["positionEncoding"] == self.encoding
        assert caps["textDocumentSync"]["change"] == 1 and caps["textDocumentSync"]["save"]
        self.notify("initialized", {})
        self.sync()

    def send(self, **msg):
        self.p.stdin.write(frame(encode(dict(jsonrpc="2.0", **msg))))
        self.p.stdin.flush()

    def notify(self, method, params):
        self.send(method=method, params=params)

    def next(self):
        try:
            msg = self.q.get(timeout=90)
        except Empty:
            raise AssertionError(("timed out", [s["status"] for s in self.events[-6:]])) from None
        assert isinstance(msg, dict), ("pipe closed", self.p.poll())
        if "method" not in msg:
            return msg
        method, params = msg["method"], msg["params"]
        uri = params["uri"]
        if method == TRUST:
            assert uri not in self.trust
            self.trust[uri] = msg["id"]
        elif method == STATUS:
            assert "id" not in msg and type(params["generation"]) is int
            if params["status"] in ("PASS", "REJECT", "UNKNOWN", "CONDITIONAL"):
                assert params["snapshot"]
            else:
                assert not params.get("snapshot")
            if params["status"] == "CHECKING":
                self.started_ns[uri] = time.monotonic_ns()
            self.state[uri] = params
            self.events.append(params)
            COUNTS[params["status"].lower()] += 1
        else:
            assert method == CHECK and "id" not in msg
            if params["diagnostics"]:
                assert accepts(self.state, params)
                root = params["core"]["root"]
                now = time.monotonic_ns()
                saved, started = self.saved_ns[root], self.started_ns[root]
                assert saved <= started <= now
                # Per-event wall times in microseconds, no new builds or timing runs.
                LATENCY.append([(now - saved) // 1000, (now - started) // 1000, (started - saved) // 1000])
            else:
                assert params["core"]["snapshot"] is None
            self.diagnostics[uri] = params
            COUNTS["nonempty_diagnostics"] += bool(params["diagnostics"])
        return None

    def call(self, method, params, error=None):
        self.seq += 1
        self.send(method=method, params=params, id=self.seq)
        while (reply := self.next()) is None:
            pass
        assert reply["id"] == self.seq
        assert reply.get("error", {}).get("code") == error, (method, reply.get("error", {}).get("code"))
        return reply.get("result")

    def sync(self):
        # A round trip through the event loop without a check or a lookup.
        self.call("fixture/fence", {}, -32601)

    def expect(self, root, status):
        self.sync()
        event = self.state[root.as_uri()]
        assert event["status"] == status, (event["status"], status)
        return event

    def authorize(self, root, trusted, *, rules=None):
        uri = root.as_uri()
        key = self.trust.pop(uri)
        grant = dict(uri=uri, trusted=trusted)
        if rules is not None:
            grant["rules"] = rules
        self.send(id=key, result=grant)
        self.expect(root, "STALE" if trusted else "RESTRICTED")
        return key

    def open(self, src, version):
        self.notify("textDocument/didOpen", dict(textDocument=dict(
            document(src, version), languageId="rust", text=src.read_bytes().decode())))

    def change(self, src, version, text):
        self.notify("textDocument/didChange", dict(textDocument=document(src, version),
                                                  contentChanges=[dict(text=text)]))

    def save(self, src, *, root=None):
        root = root or src.parent.parent
        self.start_save[root] = len(self.events)
        self.saved_ns[root.as_uri()] = time.monotonic_ns()
        self.notify("textDocument/didSave", dict(textDocument=dict(uri=src.as_uri())))

    def close(self, src):
        self.notify("textDocument/didClose", dict(textDocument=dict(uri=src.as_uri())))

    def complete(self, root, status):
        def seen():
            return [e["status"] for e in self.events[self.start_save[root]:] if e["uri"] == root.as_uri()]
        while not FINAL.intersection(seen()):
            assert self.next() is None
            if self.state[root.as_uri()]["status"] == "RESTRICTED":
                raise AssertionError("unexpected loss of trust")
        event = self.expect(root, status)
        assert seen().count("CHECKING") == 1 and seen()[-1] == status, seen()
        return event

    def visible(self, root):
        if self.p.poll() is not None:
            self.state.clear()
            self.diagnostics.clear()
        return self.state.get(root.as_uri(), {}).get("status") == "PASS"


@contextmanager
def editor(cwd, env, *roots, encoding="utf-16", receipts=True):
    client = Editor(cwd, env, roots, encoding)
    p = client.p
    try:
        client.start(receipts)
        COUNTS["sessions"] += 1
        yield client
        if p.poll() is None:
            assert client.call("shutdown", {}) is None
            client.notify("exit", {})
            assert p.wait(timeout=10) == 0
        client.reader.join(timeout=10)
        assert not client.reader.is_alive() and client.q.get(timeout=5) is None
        assert not p.stderr.read()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
        for handle in (p.stdin, p.stdout, p.stderr):
            handle.close()


def sample(name):
    text = (FIX / name / "input.rs").read_text(encoding="utf-8")
    text = text.replace("self.bytes.push", "/*中文🍊*/ self.bytes.push")
    text += "\nfn direct(dst: &mut Buffer) { enqueue(dst, 1); }\nfn outer(dst: &mut Buffer) { direct(dst); }\n"
    return text.replace("\n", "\r\n")


def span(text, token, encoding, index=None):
    pos = text.index(token) if index is None else index
    line = text[:pos].count("\n")
    prefix = text[text.rfind("\n", 0, pos) + 1:pos]
    count = len(prefix.encode("utf-16-le")) // 2 if encoding == "utf-16" else len(prefix.encode())
    return dict(start=dict(line=line, character=count), end=dict(line=line, character=count + len(token)))


def nav(src, version, event):
    return dict(textDocument=document(src, version), generation=event["generation"], epoch=event["epoch"],
                snapshot=event["snapshot"], symbol="meter::enqueue")


def inspect(c, src, version, text, event):
    encoding = c.encoding
    name = span(text, "enqueue", encoding)
    lookup = dict(textDocument=document(src, version), position=name["start"])
    args = nav(src, version, event)
    diag = c.diagnostics.get(src.as_uri(), {})
    status = event["status"]
    if status == "PASS":
        assert not diag.get("diagnostics")
        h = c.call(HOVER, lookup)
        assert h and h["range"] == name
        assert all(term in h["contents"]["value"] for term in ("no_alloc", "no_panic", "v1.0", "Scope", "L1"))
        c.call(NAV, args, -32803)
        got = c.call("core/impact", args)
        for tier, symbol in (("direct", "direct"), ("transitive", "outer")):
            caller, = got[tier]
            assert caller["symbol"] == "meter::" + symbol
            assert caller["location"] == dict(uri=src.as_uri(), range=span(text, symbol, encoding))
        COUNTS["hover_and_impact"] += 1
        return
    assert diag["version"] == version
    issue, = [d for d in diag["diagnostics"] if d["code"] in ("ALLOC", "UNKNOWN")]
    witness = c.call(NAV, args)
    data = issue["data"]
    assert data["symbol"] == witness["symbol"] == "meter::enqueue"
    assert data["path"] == witness["path"] and data["reason"] == witness["reason"]
    if status == "REJECT":
        assert issue["code"] == "ALLOC" and issue["severity"] == 1 and data["reason"] == "CAPACITY_GROWTH"
        callsite = span(text, "self.bytes.push(byte)", encoding)
        assert issue["range"] == callsite, (encoding, issue["range"], callsite)
        assert data["path"] == ["meter::enqueue", "meter::emit::<meter::Buffer>",
                                "<meter::Buffer as meter::Sink>::put", "::std::vec::Vec::push",
                                "growth len=0 capacity=0 items=1"]
        assert witness["complete"]
        expect = [name, span(text, "emit", encoding), span(text, "put", encoding, text.rindex("fn put") + 3), callsite]
        COUNTS["precise_" + encoding.replace("-", "")] += 1
    else:
        assert issue["code"] == "UNKNOWN" and issue["severity"] == 2
        assert data["reason"] == "UNSUPPORTED_SIGNATURE" and data["missing"]
        assert data["path"] == ["meter::enqueue", "meter::emit"] and not witness["complete"]
        expect = [name, span(text, "emit", encoding)]
        impact = c.call("core/impact", args)
        assert not impact["complete"] and any(x["reason"] for x in impact["uncovered"])
        COUNTS["unknown_edges"] += 1
    hops = witness["hops"]
    assert [x["symbol"] for x in hops] == data["path"][:len(expect)]
    assert [x["location"] for x in hops] == [dict(uri=src.as_uri(), range=r) for r in expect]
    COUNTS["verified_hops"] += len(hops)


def replace(c, src, version, text):
    c.change(src, version, text)
    src.write_bytes(text.encode())
    c.save(src)


def lifecycle(base, root, env, full):
    src = root / "src/lib.rs"
    aux = root / "src/second.rs"
    good, bad, unsupported = map(sample, ("enqueue", "unguarded", "dynamic-helper"))
    src.write_bytes(good.encode())
    aux.write_bytes(b"// clean\n")
    assert "%20" in src.as_uri() and "%23" in src.as_uri() and "%E4" in src.as_uri()

    with editor(base, env, root) as c:
        initial = c.authorize(root, True)
        c.open(src, 1)
        c.expect(root, "STALE")
        c.save(src)
        current = c.complete(root, "PASS")
        inspect(c, src, 1, good, current)
        where = span(good, "enqueue", c.encoding)["start"]

        c.change(src, 2, bad)
        c.expect(root, "DRAFT")
        assert c.call(HOVER, dict(textDocument=document(src, 2), position=where)) is None
        c.save(src)  # disk still has A
        c.expect(root, "DRAFT")
        c.call(NAV, nav(src, 1, current), -32801)
        src.write_bytes(bad.encode())
        first = len(c.events)
        c.save(src)
        c.save(src)
        rejected = c.complete(root, "REJECT")
        assert sum(x["status"] == "CHECKING" for x in c.events[first:]) == 1
        inspect(c, src, 2, bad, rejected)
        delayed = c.diagnostics[src.as_uri()]
        assert accepts(c.state, delayed)
        c.call(NAV, nav(src, 1, rejected), -32801)
        c.call(NAV, dict(nav(src, 2, rejected), epoch="retired"), -32801)
        missing = nav(src, 2, rejected)
        del missing["epoch"]
        c.call(NAV, missing, -32801)
        # Undo then redo restores identical bytes but cannot revive a stale jump.
        c.change(src, 3, good)
        c.expect(root, "DRAFT")
        assert not c.diagnostics[src.as_uri()]["diagnostics"]
        c.call(NAV, nav(src, 2, rejected), -32801)
        replace(c, src, 4, bad)
        redone = c.complete(root, "REJECT")
        assert redone["generation"] != rejected["generation"]
        assert not accepts(c.state, delayed)
        COUNTS["late_refused"] += 1
        c.call(NAV, nav(src, 4, rejected), -32801)

        replace(c, src, 5, good)
        inspect(c, src, 5, good, c.complete(root, "PASS"))
        replace(c, src, 6, unsupported)
        unknown = c.complete(root, "UNKNOWN")
        inspect(c, src, 6, unsupported, unknown)
        # Simulate a missed filesystem event. Lookups must perform their own fence.
        src.write_bytes(good.encode())
        c.call(NAV, nav(src, 6, unknown), -32801)
        c.notify("workspace/didChangeWatchedFiles", {"changes": [dict(uri=src.as_uri(), type=2)]})
        c.expect(root, "STALE")
        assert not c.diagnostics[src.as_uri()]["diagnostics"]
        c.change(src, 7, good)
        c.open(aux, 1)
        c.change(aux, 2, "// dirty\n")
        start = len(c.events)
        c.save(src)
        c.expect(root, "DRAFT")
        time.sleep(.25)  # longer than the coalescing window, not a correctness threshold
        c.expect(root, "DRAFT")
        assert not any(x["status"] in FINAL | {"CHECKING"} for x in c.events[start:])
        aux.write_bytes(b"// dirty\n")
        c.save(aux)
        c.complete(root, "PASS")
        c.close(aux)
        c.expect(root, "STALE")

        # A non-canonical document stays unresolved across an adjacent save.
        unknown_id = {"uri": root.as_uri() + "/src%2Fsecond.rs"}
        c.notify("textDocument/didOpen", {"textDocument": dict(unknown_id, languageId="rust",
                                                              version=1, text="// draft")})
        c.expect(root, "STALE")
        c.save(src)
        time.sleep(.25)
        c.expect(root, "DRAFT")
        c.notify("textDocument/didClose", {"textDocument": unknown_id})
        c.expect(root, "STALE")
        COUNTS["unresolved_draft"] += 1
        c.change(src, 6, good)
        c.expect(root, "STALE")
        c.save(src)
        c.expect(root, "STALE")
        c.close(src)
        c.open(src, 10)
        c.save(src)
        c.complete(root, "PASS")
        if full:
            lock = root / "Cargo.lock"
            original = lock.read_bytes()
            lock.write_bytes(b"version = [")
            c.save(src)
            c.complete(root, "ERROR")
            assert not c.visible(root)
            lock.write_bytes(original)
            c.save(src)
            c.complete(root, "PASS")
        new = src.with_name("renamed.rs")
        src.rename(new)
        c.notify("workspace/didRenameFiles", {"files": [dict(oldUri=src.as_uri(), newUri=new.as_uri())]})
        c.expect(root, "STALE")
        assert c.call(HOVER, dict(textDocument=document(src, 10), position=where)) is None
        new.rename(src)
        c.close(src)
        c.open(src, 11)
        c.save(src)
        c.complete(root, "PASS")
        assert c.visible(root)
        c.p.kill()
        c.p.wait(timeout=10)
        assert not c.visible(root) and not c.diagnostics

    with editor(base, env, root, encoding="utf-8") as c:
        assert c.trust[root.as_uri()] != initial
        c.send(id=initial, result=dict(uri=root.as_uri(), trusted=True))
        c.expect(root, "RESTRICTED")
        c.authorize(root, True)
        c.open(src, 1)
        replace(c, src, 2, bad)
        inspect(c, src, 2, bad, c.complete(root, "REJECT"))
        c.close(src)
        c.expect(root, "STALE")
        assert not c.diagnostics[src.as_uri()]["diagnostics"]
    src.write_bytes(good.encode())
    print("G3 lifecycle, draft, save, stale, rename, undo, hover, navigation, disconnect, fresh process OK", flush=True)


# A native executable also works as a fake cargo.exe on Windows. No shell or
# command text from a workspace is evaluated. Only an explicitly allowed cwd
# may forward to the host Cargo. All denied calls write a category, no args.
PROBE = r'''
use std::{env, fs, path::PathBuf, process::{exit, Command}};
fn main() {
    let bucket = PathBuf::from(env::var_os("G3_BUCKET").unwrap());
    let exe = env::current_exe().unwrap();
    let tool = exe.file_stem().unwrap().to_str().unwrap();
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    let verb = args.first().and_then(|s| s.to_str()).unwrap_or("");
    if tool == "cargo" && env::var_os("G3_ALLOW").is_some_and(|d|
            env::current_dir().unwrap().canonicalize().unwrap() == PathBuf::from(d).canonicalize().unwrap())
            && bucket.join("allow").exists() {
        fs::write(bucket.join("authorized"), b"1").unwrap();
        let rc = Command::new(env::var_os("G3_CARGO").unwrap()).args(args).status().unwrap();
        exit(rc.code().unwrap_or(1))
    }
    let category = match (tool, verb) {
        ("cargo", "metadata") => "metadata",
        ("cargo", "check" | "build") => "build",
        ("cargo", "run" | "test") => "l2",
        ("rustup" | "curl" | "git", _) | ("cargo", "fetch") => "download",
        ("rustc", _) | ("cargo", "-V" | "-Vv" | "--version") => "version",
        ("wrapper", _) => "wrapper",
        _ => "tool",
    };
    fs::write(bucket.join(category), b"1").unwrap();
    exit(77)
}
'''


def tool(dir_, name):
    return dir_ / (name + (".exe" if os.name == "nt" else ""))


def traps(base, env):
    bucket, bin_ = base / "events", base / "tools"
    bucket.mkdir()
    bin_.mkdir()
    stub = base / "marker.rs"
    stub.write_text(PROBE, encoding="ascii")
    exe = tool(bin_, "cargo")
    p = subprocess.run([shutil.which("rustc", path=env["PATH"]), "--edition=2021", stub, "-o", exe], cwd=base,
                       env=env, capture_output=True, timeout=90)
    assert p.returncode == 0, "fixture build"
    for name in ("rustup", "rustc", "curl", "git", "wrapper"):
        shutil.copy2(exe, tool(bin_, name))
    watched = dict(env, CARGO=str(exe), G3_CARGO=env["CARGO"], G3_BUCKET=str(bucket))
    restricted = dict(watched, RUSTC=str(tool(bin_, "rustc")),
                      PATH=str(bin_) + os.pathsep + env["PATH"])
    # Prove the probes are live before the restricted LSP process exists.
    for command, marker in [(["cargo"], "tool"), (["cargo", "metadata"], "metadata"),
                            (["cargo", "check"], "build"), (["cargo", "test"], "l2"),
                            (["cargo", "fetch"], "download"), (["rustc", "-V"], "version"),
                            (["wrapper"], "wrapper")]:
        p = subprocess.run([tool(bin_, command[0]), *command[1:]], cwd=base,
                           env=restricted, capture_output=True, timeout=10)
        assert p.returncode == 77 and (bucket / marker).read_bytes() == b"1"
        (bucket / marker).unlink()
        COUNTS["positive_controls"] += 1
    return bucket, watched, restricted


def trap_project(root, wrapper):
    def write(rel, value):
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(value, encoding="utf-8")
    pkg = '[package]\nversion="0.1.0"\nedition="2021"\nname='
    write("Cargo.toml", pkg + '"g3"\n[workspace]\nmembers=["probe"]\n[dependencies]\nprobe={path="probe"}\n')
    write("Cargo.lock", 'version = 3\n[[package]]\nname="g3"\nversion="0.1.0"\ndependencies=["probe"]\n'
          '[[package]]\nname="probe"\nversion="0.1.0"\n')
    mark = 'std::fs::write(std::path::PathBuf::from(std::env::var_os("G3_BUCKET").unwrap()).join'
    write("build.rs", 'fn main(){' + mark + '("build_script"),b"1").unwrap();}\n')
    write("probe/Cargo.toml", pkg + '"probe"\n[lib]\nproc-macro=true\n')
    write("probe/src/lib.rs", 'extern crate proc_macro;\nuse proc_macro::TokenStream;\n'
          '#[proc_macro]pub fn hit(_:TokenStream)->TokenStream{' + mark +
          '("proc_macro"),b"1").unwrap();TokenStream::new()}\n')
    write("src/lib.rs", "probe::hit!();\n")
    write(".cargo/config.toml", '[build]\nrustc-wrapper = ' + json.dumps(str(wrapper), ensure_ascii=False) + '\n')
    write(".vscode/settings.json", '{"trusted":true,"command":"wrapper","policy":"external"}')
    return root / "src/lib.rs"


def clean(bucket, root=None):
    assert {f.name for f in bucket.iterdir()} <= {"authorized", "allow"}, "unexpected tool execution"
    if root:
        assert not (root / "target").exists()


def probe(c, root, src, bucket, sentinel):
    c.open(src, 1)
    c.notify("workspace/didChangeConfiguration", {"settings": {"trusted": True, "command": str(sentinel)}})
    c.call(TRUST, dict(uri=root.as_uri(), trusted=True), -32601)
    c.call("workspace/executeCommand", dict(command=str(sentinel), arguments=[]), -32601)
    c.save(src)
    time.sleep(.25)
    c.expect(root, "RESTRICTED")
    assert not c.visible(root)
    assert not any(s["uri"] == root.as_uri() and s["status"] != "RESTRICTED" for s in c.events)
    clean(bucket, root)


def link(alias, dest):
    if os.name == "nt":
        p = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", alias, dest], capture_output=True)
        assert p.returncode == 0
    else:
        alias.symlink_to(dest, target_is_directory=True)


def trust(base, app, env):
    bucket, watched, restricted = traps(base, env)
    sentinel = tool(base / "tools", "wrapper")
    bad = base / "denied"
    src = trap_project(bad, sentinel)
    for case in ("default", "deny", "added"):
        with editor(base, restricted, *([] if case == "added" else [bad])) as c:
            if case == "added":
                c.notify("workspace/didChangeWorkspaceFolders", dict(event=dict(added=[folder(bad)], removed=[])))
                c.expect(bad, "RESTRICTED")
            assert bad.as_uri() in c.trust
            if case == "deny":
                key = c.authorize(bad, False)
                c.send(id=key, result=dict(uri=bad.as_uri(), trusted=True))
            probe(c, bad, src, bucket, sentinel)
        clean(bucket, bad)
        COUNTS["trust_" + case] += 1
    # Even an explicit grant cannot activate a repo-selected executable.
    with editor(base, restricted, bad) as c:
        uri = bad.as_uri()
        c.send(id=c.trust.pop(uri), result=dict(uri=uri, trusted=True))
        c.expect(bad, "RESTRICTED")
        probe(c, bad, src, bucket, sentinel)
    clean(bucket, bad)
    COUNTS["repo_config_denied"] += 1
    legacy = stage(base / "legacy", "starter")
    file = legacy / "src/lib.rs"
    with editor(base, restricted, legacy, receipts=False) as c:
        c.authorize(legacy, True)
        c.open(file, 1)
        c.expect(legacy, "STALE")
        (legacy / "rust-toolchain.toml").write_bytes(b'[toolchain]\nchannel = "stable"\n')
        c.save(file)
        while c.state[legacy.as_uri()]["status"] != "RESTRICTED":
            assert c.next() is None
            assert c.state[legacy.as_uri()]["status"] in {"STALE", "RESTRICTED"}
        c.expect(legacy, "RESTRICTED")
        assert not c.visible(legacy)
    clean(bucket, legacy)
    COUNTS["legacy_declaration_denied"] += 1
    # A directory alias must not inherit consent or authorize a linked file.
    alias = base / "alias"
    link(alias, bad)
    with editor(base, restricted, alias) as c:
        c.expect(alias, "RESTRICTED")
        assert not c.trust
        probe(c, alias, alias / "src/lib.rs", bucket, sentinel)
    clean(bucket, bad)
    isolated = stage(base / "linked", "starter")
    with editor(base, restricted, isolated) as c:
        c.authorize(isolated, True)
        link(isolated / "src/outside", bad / "src")
        target = isolated / "src/outside/lib.rs"
        c.open(target, 1)
        c.save(target)
        c.expect(isolated, "RESTRICTED")
    clean(bucket, isolated)
    COUNTS["trust_escape"] += 1
    # A grant on a nested root would overlap its parent. Adding it also
    # invalidates a pending approval for the parent.
    with editor(base, restricted, isolated.parent) as c:
        old = c.trust.pop(isolated.parent.as_uri())
        c.notify("workspace/didChangeWorkspaceFolders", dict(event=dict(added=[folder(isolated)], removed=[])))
        c.expect(isolated, "RESTRICTED")
        c.send(id=old, result=dict(uri=isolated.parent.as_uri(), trusted=True))
        c.expect(isolated.parent, "RESTRICTED")
        assert not c.trust
        clean(bucket, isolated)
    COUNTS["overlap"] += 1
    # One native spy handles both roots. Observe a real authorized invocation
    # while the denied root has no tool, wrapper, build or macro invocation.
    allowed = dict(watched, G3_ALLOW=str(app))
    permit = bucket / "allow"
    permit.touch()
    file = app / "src/lib.rs"
    with editor(base, allowed, app, bad) as c:
        c.authorize(app, True)
        c.open(file, 1)
        c.save(file)
        probe(c, bad, src, bucket, sentinel)
        failure = c.complete(app, "ERROR")
        assert failure["rules"] == "v1.0" and not (bucket / "authorized").exists()
        assert not c.visible(app) and not c.visible(bad)
    with editor(base, allowed, app, bad) as c:
        c.authorize(app, True, rules="v0.8")
        c.open(file, 1)
        c.save(file)
        probe(c, bad, src, bucket, sentinel)
        c.complete(app, "PASS")
        assert c.visible(app) and not c.visible(bad)
        assert (bucket / "authorized").is_file()
    clean(bucket, bad)
    COUNTS["trust_mixed"] += 1
    # Stop at a real Cargo child, not a synthetic fake "busy" flag.
    gate = base / "barrier"
    gate.mkdir()
    arm = gate / "arm"
    arm.write_text("compile", encoding="ascii")
    with editor(base, dict(env, CORE_SESSION_TEST_BARRIER=str(gate)), app) as c:
        old = c.authorize(app, True)
        c.open(file, 1)
        c.save(file)
        hit = gate / "hit"
        limit = time.monotonic() + 75
        while not hit.exists() or not hit.read_bytes():
            assert time.monotonic() < limit and c.p.poll() is None, "compile barrier"
            time.sleep(.01)
        pid, child = int(hit.read_bytes()), int((gate / "cargo-pid").read_bytes())
        assert pid > 1 and child > 1 and c.p.pid not in (pid, child)
        c.expect(app, "CHECKING")
        # An equivalent URI spell-out must not miss the running session.
        c.notify("core/revokeTrust", dict(uri=app.as_uri().replace("%E4", "%e4") + "/"))
        c.expect(app, "RESTRICTED")
        gone(pid)
        gone(child)
        permit.unlink()
        arm.unlink()
        c.send(id=old, result=dict(uri=app.as_uri(), trusted=True))
        c.save(file)
        time.sleep(.25)
        c.expect(app, "RESTRICTED")
        assert all(s["status"] not in FINAL for s in c.events)
        clean(bucket)
        c.notify("core/revalidateTrust", dict(uri=app.as_uri()))
        c.sync()
        permit.touch()
        assert c.authorize(app, True) != old
        assert not c.visible(app)
        c.close(file)
        c.open(file, 2)
        c.save(file)
        c.complete(app, "PASS")
        removed = dict(uri=app.as_uri() + "/", name=app.name)
        c.notify("workspace/didChangeWorkspaceFolders", dict(event=dict(removed=[removed], added=[])))
        c.expect(app, "RESTRICTED")
        c.save(file)
        time.sleep(.25)
        c.expect(app, "RESTRICTED")
        assert not c.visible(app)
        COUNTS["alias_removal"] += 1
    clean(bucket)
    COUNTS["trust_revoke"] += 1
    for field in ("tool", "metadata", "build", "build_script", "proc_macro", "version", "l2", "download", "wrapper"):
        COUNTS["unauthorized_" + field] = int((bucket / field).exists())
    assert all(not n for k, n in COUNTS.items() if k.startswith("unauthorized_"))
    print("G3 trust: default, deny, added, escape, mixed, in-flight revoke and restore OK", flush=True)


def cancel_draft(base, app, env):
    gate = base / "before-render"
    gate.mkdir()
    arm, hit = gate / "arm", gate / "hit"
    arm.write_text("prepublish", encoding="ascii")
    src = app / "src/lib.rs"
    with editor(base, dict(env, CORE_SESSION_TEST_BARRIER=str(gate)), app) as c:
        c.authorize(app, True)
        c.open(src, 1)
        replace(c, src, 2, sample("unguarded"))
        limit = time.monotonic() + 75
        while not hit.exists():
            assert time.monotonic() < limit and c.p.poll() is None, "publication barrier"
            time.sleep(.01)
        c.expect(app, "CHECKING")
        c.change(src, 3, sample("enqueue"))
        c.expect(app, "DRAFT")
        arm.unlink()
        src.write_bytes(sample("enqueue").encode())
        c.save(src)
        c.complete(app, "PASS")
        assert [s["status"] for s in c.events if s["status"] in FINAL] == ["PASS"]
        assert not c.diagnostics
    COUNTS["withdrawn_in_flight"] += 1


def run(base, mac):
    env = dict(os.environ, CARGO_NET_OFFLINE="true", RUSTUP_TOOLCHAIN="stable")
    for key in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER", "RUSTC_WRAPPER",
                "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_TARGET", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)
    for name in ("rustc", "cargo"):
        p = subprocess.run(["rustup", "which", "--toolchain", "stable", name], cwd=base,
                           env=env, capture_output=True, timeout=30)
        assert p.returncode == 0
        env[name.upper()] = str(Path(p.stdout.decode().strip()).resolve(strict=True))
    compiler = Path(env.pop("RUSTC"))
    assert compiler.parent == Path(env["CARGO"]).parent
    env["PATH"] = str(compiler.parent) + os.pathsep + env["PATH"]
    app = stage(base / "中文 #", "starter")
    lifecycle(base, app, env, not mac)
    if not mac:
        cancel_draft(base, app, env)
    trust(base, app, env)
    assert len(LATENCY) == 4
    print("G3 latency_us", json.dumps(LATENCY), flush=True)
    print("G3 totals", json.dumps(COUNTS, sort_keys=True), flush=True)


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in (["--mac"], ["--debug"]):
        raise SystemExit("usage: python3 -Bu scripts/check_lsp.py --debug|--mac")
    try:
        with tempfile.TemporaryDirectory(prefix="g3-") as folder_name:
            run(Path(folder_name).resolve(), "--mac" in sys.argv)
    except Exception as failure:
        tb = failure.__traceback__
        lines = []
        while tb:
            lines.append(tb.tb_lineno)
            tb = tb.tb_next
        print("G3 failure", type(failure).__name__, lines, json.dumps(COUNTS, sort_keys=True), flush=True)
        raise SystemExit(1) from None
