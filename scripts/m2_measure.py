"""Public G2 fixtures, invocation boundaries and independent evidence checks."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
from time import perf_counter_ns as now

from session_client import Client
from v05.public import prepare, require, sha

ROOT = Path(__file__).resolve().parents[1]
from cost_inputs import COST, inputs as INPUTS
LOCK = COST / "frozen.json"
LOCK_SHA = "6b4743f9ba8aecdbd7c2bcc3bdd386fcc7b3fa5719c51ce08e43c55590016edc"
from published import HOSTS, sdk_08
HOST, RELEASE = HOSTS[platform.system()]
EXE = "cargo-core.exe" if os.name == "nt" else "cargo-core"
RULE = "v0.8"
OFF = dict(metadata=3, tools=3, cli=1, check=1)
SELECT = dict(rules=RULE, target=None, package=None, features=[], profile="dev")


def output(*command):
    return subprocess.run(command, capture_output=True, check=True, timeout=30,
                          encoding="utf-8").stdout.strip()


def tools():
    home = Path(output("rustup", "show", "home")).resolve(strict=True)
    result = {}
    for name in ("cargo", "rustc"):
        path = Path(output("rustup", "which", "--toolchain", "stable", name)).resolve(strict=True)
        require(path.parents[2] == home / "toolchains" and path.parent.name == "bin", "rustup home")
        version = output(path, "-Vv")
        require(("host: " + HOST) in version.splitlines(), "host mismatch")
        result[name] = path
    require(result["cargo"].parent == result["rustc"].parent, "split toolchain")
    return result


def frozen(path, data):
    # The two SDK and fixture manifests in the historical lock predate the
    # product version bump. Reconstruct only those bytes and require exact SHA.
    if Path(path).name in ("Cargo.toml", "Cargo.lock"):
        return data.replace(b'0.8.0"', b'0.5.0"')
    return data


def shared_inputs(name):
    return {k: sdk_08(v) if k in ("Cargo.toml", "Cargo.lock") else v for k, v in INPUTS(name).items()}


def fixture(name, case):
    files = shared_inputs(name)
    expected = {k: hashlib.sha256(frozen(k, v)).hexdigest() for k, v in files.items()}
    require(expected == case.get("archived_files", case["files"]), "fixture hash")
    old, new = [s.encode() for s in case["edit"]]
    clean = files["src/lib.rs"]
    require(clean.count(old) == 1, "edit count")
    changed = clean.replace(old, new)
    require(hashlib.sha256(changed).hexdigest() == case["edited_sha256"], "edit hash")
    return files, changed


def preflight():
    require(sha(LOCK) == LOCK_SHA, "frozen experiment changed")
    pins = json.loads(LOCK.read_bytes())
    require(set(pins["cases"]) == {"starter", "concrete"}, "suite selection")
    for name, case in pins["cases"].items():
        fixture(name, case)
    for key, expected in pins["sdk"].items():
        require(hashlib.sha256(frozen(key, sdk_08((ROOT / key).read_bytes()))).hexdigest() == expected, "SDK drift")
    pins["sdk"] = {k: hashlib.sha256(sdk_08((ROOT / k).read_bytes())).hexdigest() for k in pins["sdk"]}
    for name, case in pins["cases"].items():
        case["archived_files"] = case["files"]
        case["files"] = {k: hashlib.sha256(raw).hexdigest() for k, raw in shared_inputs(name).items()}
    return pins


def breakdown(measure, wall, service):
    # Keep only explicitly numeric and categorical evidence, never command
    # lines, env, worktree paths or raw compiler output.
    calls = {k: measure["calls"][k] for k in OFF}
    require(all(type(n) is int and n >= 0 for n in calls.values()), "call counters")
    require(calls["check"] == 1 and measure["extra_checks"] == measure["pool_builds"] == 0,
            "compile count")
    reuse = {k: measure["reuse"][k] for k in ("tools", "cli", "metadata")}
    require(all(isinstance(v, str) and re.fullmatch(r"[\w.-]{1,64}", v) for v in reuse.values()),
            "reuse categories")
    ns = measure["ns"]
    stages = {k: ns[k] for k in ("metadata", "tools", "cli", "revalidate", "cargo_check")}
    stages["worker_other"] = ns["worker_total"] - sum(stages.values())
    if service:
        stages["worker_launch_ipc_exit"] = ns["process"] - ns["worker_total"]
    stages["outer"] = wall - sum(stages.values())
    require(all(type(n) is int and n >= 0 for n in stages.values()) and sum(stages.values()) == wall,
            "overlapping timers")
    return dict(calls=calls, reuse=reuse, exclusive_ns=stages,
                direct_probes_and_check=calls["metadata"] + calls["tools"] + calls["check"])


class Site:
    def __init__(self, base, name, pins, binaries, toolchain, mode, service, record):
        self.service, self.mode, self.record = service, mode, record
        self.base = base
        base.mkdir()
        self.name, self.case, self.sdk = name, pins["cases"][name], pins["sdk"]
        self.cli, self.binary = binaries["release" if mode == "release" else "candidate"]
        self.env = prepare(base, self.cli)
        for key in self.sdk:
            if Path(key).name == "Cargo.toml":
                path = base / key
                path.write_bytes(sdk_08(path.read_bytes()))
        for key in ("CARGO_TARGET_DIR", "RUSTC", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC_WRAPPER",
                    "RUSTC_WORKSPACE_WRAPPER", "CORE_SESSION_TEST_BARRIER", "CORE_S_MEASURE", "CORE_S_REUSE"):
            self.env.pop(key, None)
        self.env.update(CARGO=str(toolchain["cargo"]), RUSTUP_TOOLCHAIN="stable",
                        PATH=str(toolchain["rustc"].parent)+os.pathsep+self.env["PATH"],
                        RUSTUP_HOME=str(toolchain["rustc"].parents[3]))
        if mode != "release":
            self.env.update(CORE_S_REUSE=mode, CORE_S_MEASURE="1")
        self.app = base / "examples" / name
        files, self.changed = fixture(name, self.case)
        self.clean = files["src/lib.rs"]
        for key, data in files.items():
            path = self.app / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.source = self.app / "src/lib.rs"
        self.identities = {}
        self.binding = None
        self.client = None
        self.checks = 0
        self.verify_inputs(False)

    def verify_inputs(self, edited):
        expected = self.case["files"].copy()
        if edited:
            expected["src/lib.rs"] = self.case["edited_sha256"]
        require(all(sha(self.app / f) == h for f, h in expected.items()), "input drift")
        require(all(sha(self.base / f) == h for f, h in self.sdk.items()), "SDK drift")

    def __enter__(self):
        if self.service:
            start = now()
            self.client = Client(self.base, self.env).__enter__()
            try:
                self.record("handshake", ns=now() - start)
                start = now()
                self.ws = self.client.open(self.app, rules=RULE)
                self.record("open", ns=now() - start)
            except BaseException:
                self.client.stop()
                raise
        return self

    def __exit__(self, kind, value, trace):
        if self.client:
            self.client.__exit__(kind, value, trace)
            if kind is None:
                c = self.client.counters
                require(c["published"] == c["executed"] == self.checks
                        and c["merged"] == c["cancelled"] == c["rejected"] == 0, "shutdown counters")
                self.record("shutdown", counters=c)

    def invalidate(self, action):
        if not self.client:
            return
        ws = self.ws
        require(ws.visible is not None, "no visible evidence")
        previous = ws.withdraw
        marks = []

        def observe(*args):
            previous(*args)
            require(ws.visible is None, "late withdrawal")
            marks.append(now())

        ws.withdraw = observe
        method = getattr(self.client, action)
        start = now()
        try:
            method(ws)
            end = now()
        finally:
            ws.withdraw = previous
        require(len(marks) == 1 and ws.visible is None, "withdrawal count")
        self.record("withdraw", action=action, ns=marks[0] - start, acknowledged_ns=end - start)

    def invoke(self):
        if self.client:
            c = self.client
            start = now()
            key = c.begin(self.ws)
            notice = None
            while key not in c.replies:
                old = len(c.events)
                c.pump()
                if len(c.events) > old and c.events[-1]["status"] == "CHECKING":
                    notice = now() - start
            result = c.wait(key)
            doc = self.ws.render(key, result)
            require(result["exit_code"] == 0 and self.ws.visible == doc and notice is not None, "dispatch")
            return doc, result["measure"]["cache"], result["measure"], notice, start
        argv = [self.env["CARGO"], "core", "check", "--json", "--stats", "--preview-stats", "--rules", RULE]
        start = now()
        proc = subprocess.run(argv, cwd=self.app, env=self.env, capture_output=True, timeout=300)
        require(proc.returncode == 0, "CLI check exit")
        doc = json.loads(proc.stdout)
        require(doc.pop("preview_cache") == [], "CLI preview")
        cache = doc.pop("cache")
        measure = None
        if self.mode != "release":
            line, = [line for line in proc.stderr.splitlines() if line.startswith(b"core-m2 ")]
            measure = json.loads(line[len(b"core-m2 "):])
        return doc, cache, measure, None, start

    def check(self, phase):
        edited = phase == "edit"
        self.verify_inputs(edited)
        self.record("attempt", phase=phase)
        doc, cache, measure, notice, start = self.invoke()
        root, visited = self.case["root"], sorted(self.case["visited"])
        require(doc["schema"] == "core.agent.v1" and doc["command"] == "check" and doc["rules"] == RULE
                and doc["status"] == "PASS" and doc["coverage"] == dict(roots=1, checked=len(visited), unknown=0)
                and not doc["diagnostics"], "unexpected verdict")
        snap = doc["snapshot"]
        require(cache["published"] and not cache.get("previews"), "preview or unpublished")
        if phase == "warm":
            require(cache["read"] == "same" and cache["reused"] == {root: "footprint"}
                    and not cache["executed"] and not cache["invalidated"], "no footprint hit")
        else:
            require(cache["executed"] == [root] and cache["visited"] == visited and not cache["reused"],
                    "missing reanalysis")
            if phase != "initial":
                require(cache["read"] == "changed" and set(cache["invalidated"]) == set(visited), "wrong invalidation")
        require(self.identities.setdefault(edited, snap) == snap
                and len(set(self.identities.values())) == len(self.identities), "snapshot mismatch")
        wall = now() - start
        # Independent disk auditing is outside the request clock on both arms.
        evidence = self.inspect(snap)
        self.verify_inputs(edited)
        facts = breakdown(measure, wall, self.service) if measure is not None else {}
        view = json.dumps({k: v for k, v in doc.items() if k != "snapshot"}, sort_keys=True).encode()
        row = dict(ns=wall, queue_to_notice_ns=notice, snapshot=snap, **facts, **evidence,
                   verdict_sha256=hashlib.sha256(view).hexdigest(),
                   read=cache["read"], visited=cache["visited"], executed=cache["executed"],
                   invalidated=cache["invalidated"], footprint_hit=bool(cache["reused"]))
        self.record("check", phase=phase, **row)
        self.checks += 1
        return row

    def inspect(self, snapshot):
        state, = (self.app / "target/core/v1").glob("*/state.json")
        payload = json.loads(state.read_bytes())["payload"]
        require(payload["schema"] == "core.cache.v1" and payload["status"] == "PASS"
                and payload["snapshot"] == snapshot, "wrong cached generation")
        tools = payload["binding"]["tools"]
        engine = "0.8.0" if self.mode == "release" else "1.0.0"
        require(tools["binary"] == self.binary and tools["rules"] == RULE and tools["engine"] == engine
                and tools["select"] == SELECT and tools["host"] == HOST, "tool identity")
        identity = {k: tools[k] for k in ("host", "compiler", "cargo", "cfg", "flags")}
        if self.binding is None:
            self.binding = identity
            self.record("tools", binding=identity)
        require(self.binding == identity, "tool changed")
        db, root = payload["database"], self.case["root"]
        require(set(db["ledger"]["roots"]) == {root} and db["symbols"][root]["evidence"] == "verified",
                "non-independent proof")
        require(not any((self.base / "owner" / key).exists() for key in
                        (".core-s-pins-v1", ".core-s-material-v1")), "pool created")
        count = sum(len(row.get("instances", {})) for row in db["symbols"].values())
        require(count == 0, "unexpected local specialization")
        return dict(local_instances=count, status="PASS", extra_checks=0, pool_builds=0)

    def sample(self):
        self.source.write_bytes(self.changed)
        try:
            self.invalidate("invalidate")
            row = self.check("edit")
        finally:
            self.source.write_bytes(self.clean)
        self.invalidate("invalidate")
        self.check("restore")
        return row
