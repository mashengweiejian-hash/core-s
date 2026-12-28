"""G1. Offline public fixtures only. The caller provisions the two stable targets."""
from itertools import permutations
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import tempfile

from check_lsp import editor
from check_session import denied, gate
from session_client import Client
from v04.mixed.lab import Lab, ROOT

ARM, X86 = TARGETS = ("aarch64-unknown-none", "x86_64-unknown-none")
V8 = "v0.8"
HOST_RULES = [f"v0.{i}" for i in range(1, 7)]
ATTR = "#[core_contracts::contract(no_alloc, no_panic)]\n"
NO = "#![no_std]\n"
ALLOC = "extern crate alloc;\n"
SAFE = ATTR + "pub fn probe(x:u8)->u8 { core::cmp::min(x,7) }\n"
COMMON = SAFE + ATTR + "pub fn width()->usize { core::mem::size_of::<usize>() }\n"
READ = ATTR + "pub fn read(v:&alloc::vec::Vec<u8>)->usize { v.len() }\n"
BAD = ATTR + "pub fn probe(x:u8)->u8 { x+1 }\n"
SPLIT = (NO + '#[cfg(target_arch="aarch64")]\n' + SAFE
         + '#[cfg(target_arch="x86_64")]\n' + BAD)
MARK = "G1-RECORD"


def emit(case, **row):
    print(MARK, json.dumps(dict(case=case, **row), sort_keys=True, separators=(",", ":")), flush=True)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verdict(doc):
    # Cache bookkeeping is request-specific. All proof fields must agree.
    return {key: doc[key] for key in ("rules", "snapshot", "status", "coverage", "diagnostics", "platform", "l2")}


def invoke(cmd, cwd, env):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=180)
    if p.returncode:
        # Only fixed labels and compiler error categories enter CI.
        import re
        raise AssertionError((Path(cmd[0]).name, cmd[1], p.returncode,
                              re.findall(r"E\d{4}", p.stderr.decode(errors="replace"))[:4]))
    return p.stdout


class Trial:
    def __init__(self, base):
        self.cli = Path(shutil.which("cargo-core")).resolve()
        lab = Lab(base / "lab", self.cli)
        self.lab = lab
        self.repo = lab.work / "repo"
        self.app = self.repo / "examples/starter"
        shutil.copytree(ROOT / "examples/starter", self.app, ignore=shutil.ignore_patterns("target"))
        self.env = dict(lab.env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.env.pop("CARGO_PROFILE_DEV_DEBUG", None)
        self.src = self.app / "src/lib.rs"
        self.manifest = self.app / "Cargo.toml"
        self.base = base
        emit("tools", host=lab.host, cli=sha(self.cli),
             rustc=invoke(["rustc", "--version"], self.app, self.env).decode().strip(),
             cargo=invoke(["cargo", "--version"], self.app, self.env).decode().strip())

    def source(self, text):
        self.src.write_bytes(text.encode())

    def request(self, target=None, *args, rule=V8, rc=0, env=None):
        cmd = [self.cli, *(args or ["check"]), "--json"]
        if rule:
            cmd += ["--rules", rule]
        if target:
            cmd += ["--target", target]
        p = subprocess.run(cmd, cwd=self.app, env=env or self.env, capture_output=True, timeout=180)
        assert p.stdout and not p.stderr, ("unexpected output", p.returncode)
        doc = json.loads(p.stdout)
        reasons = [d["reason"] for d in doc.get("diagnostics", []) if d["severity"] != "warning"]
        assert p.returncode == rc, (cmd[1], target, rule, p.returncode, rc, doc.get("status"),
                                    reasons, [d.get("code") for d in doc.get("diagnostics", [])], doc.get("stage"), doc.get("incomplete"))
        if rule == V8 and rc != 3:
            assert doc.get("rules") == rule
        return doc

    def stale(self, target, old, rule, symbol):
        for cmd in ("query", "impact"):
            d = self.request(target, cmd, symbol, "--snapshot", old, rule=rule, rc=2)
            assert d["status"] == "STALE" and not {"result", "cache"} & d.keys()

    def versions(self):
        self.source(self.src.read_text().replace("#[core_contracts::entry(use_units)]\n", ""))
        stamps = {}
        for rule in [*HOST_RULES, V8]:
            d = self.request(None, "check", "--stats", rule=rule)
            assert d["status"] == "PASS" and not d["cache"]["reused"]
            stamps[rule] = d["snapshot"]
        assert len(set(stamps.values())) == 7
        assert self.request(rule=None)["snapshot"] == stamps[V8]
        d = self.request(rule="v0.7", rc=3)
        assert "rules" not in d and d["diagnostics"][0]["reason"] == "BAD_RULES"
        for rule in [*HOST_RULES, V8]:
            d = self.request(None, "check", "--not-a-real-option", rule=rule, rc=3)
            assert "rules" not in d and d["diagnostics"][0]["reason"] == "BAD_ARGUMENT"
        old = extra = 0
        for a, b in permutations(stamps, 2):
            self.stale(None, stamps[a], b, "meter::spend")
            if V8 in (a, b):
                extra += 2
            else:
                old += 2
        assert (old, extra) == (60, 24)
        emit("rules", old_stale=old, additional_stale=extra, default=V8, rejected="v0.7")

    def build(self, target, command):
        output = invoke(["cargo", command, "--frozen", "--lib", "--target", target,
                         "--message-format=json"], self.app, self.env)
        roles = {}
        for line in output.splitlines():
            event = json.loads(line)
            if event["reason"] != "compiler-artifact":
                continue
            name = event["target"]["name"]
            if name not in ("core_contracts", "core_spec", "meter"):
                continue
            kind = "proc-macro" if name == "core_contracts" else "lib"
            assert name not in roles and event["target"]["kind"] == [kind]
            assert Path(event["target"]["src_path"]).resolve() == (
                (self.src if name == "meter" else self.repo / "crates" / name.replace("_", "-") / "src/lib.rs").resolve())
            base = self.app / "target"
            if name == "meter":
                base /= target
            suffix = ((".dll", ".so", ".dylib") if name == "core_contracts"
                      else (".rmeta" if command == "check" and name == "meter" else ".rlib",))
            files = [Path(p).resolve() for p in event["filenames"] if p.endswith(suffix)]
            assert files and all(f.is_relative_to(base / "debug") and f.stat().st_size for f in files)
            roles[name] = sha(files[0])
        assert set(roles) == {"meter", "core_contracts", "core_spec"}
        return roles

    def matrix(self):
        for mode, source in [("core", NO + COMMON), ("alloc", NO + ALLOC + COMMON + READ)]:
            self.source(source)
            for target in TARGETS:
                check, build = [self.build(target, cmd) for cmd in ("check", "build")]
                d = self.request(target, "check", "--stats")
                p = d["platform"]
                assert d["status"] == "PASS" and d["l2"]["executed"] is False
                assert (p["triple"], p["pointer_width"], p["endian"], p["panic"],
                        p["overflow_checks"]) == (target, 64, "little", "abort", True)
                assert {"core_contracts", "core_spec"} <= set(p["host_sdk"])
                assert p["target_units"] == ["meter"] and p["graph"] and p["libraries"]
                assert d["coverage"]["roots"] == d["coverage"]["checked"] == (2 if mode == "core" else 3)
                assert not d["cache"]["reused"]
                warm = self.request(target, "check", "--stats")
                assert warm["cache"]["read"] == "same" and warm["cache"]["reused"]
                cold = self.request(target, "check", "--cold")
                assert verdict(warm) == verdict(d) == verdict(cold)
                emit("compiled", target=target, mode=mode, check=check, build=build, roots=d["coverage"]["roots"],
                     platform=p, snapshot=d["snapshot"], source=sha(self.src), status=d["status"],
                     warm_matches_cold=True, l2_executed=d["l2"]["executed"])
            for t in TARGETS:
                self.source(NO + (ALLOC if mode == "alloc" else "") + BAD)
                d = self.request(t, rc=1)
                assert any(r["reason"] == "OVERFLOW" for r in d["diagnostics"])
                emit("counterexample", target=t, mode=mode, reason="OVERFLOW")

    def switch(self):
        self.source(SPLIT)
        first = self.request(ARM)
        detailed = self.request(ARM, "check", "--schema", "core.agent.v3", "--stats", "--preview-stats")
        assert detailed["suggestions"]["status"] == "disabled" and detailed["preview_cache"] == []
        assert detailed["l2"]["executed"] is False and detailed["coverage"]["V"] == 1
        assert detailed["platform"]["triple"] == ARM
        assert self.request(ARM, "query", "meter::probe", "--snapshot", first["snapshot"])["result"]["evidence"] == "verified"
        self.stale(X86, first["snapshot"], V8, "meter::probe")
        bad = self.request(X86, "check", "--stats", rc=1)
        assert bad["snapshot"] != first["snapshot"] and not bad["cache"]["reused"]
        assert any(d["reason"] == "OVERFLOW" for d in bad["diagnostics"])
        self.stale(ARM, bad["snapshot"], V8, "meter::probe")
        restored = self.request(ARM, "check", "--stats")
        assert restored["snapshot"] == first["snapshot"] and not restored["cache"]["reused"]
        for args in [("verify", "meter::probe", "--seed", "7"), ("replay", "ce_" + "0"*64)]:
            d = self.request(ARM, *args, rc=2)
            assert d["l2"] == dict(status="NOT_RUN", reason="CROSS_TARGET", executed=False)
        emit("switch", sequence=["PASS", "REJECT", "PASS"], stale=4, l2_executed=False)

    def negatives(self):
        reasons = {}
        def blocked(label, *args, t=ARM, **kw):
            d = self.request(t, *args, rc=2, **kw)
            assert d["status"] == "UNKNOWN" and not d.get("result"), label
            reasons[label] = [r["reason"] for r in d["diagnostics"] if r["severity"] != "warning"][0]
        for old in HOST_RULES:
            blocked(old, rule=old)
        blocked("json", t="custom.json")
        blocked("other", t="wasm32-unknown-unknown")
        blocked("env", env=dict(self.env, CARGO_BUILD_TARGET=X86))
        blocked("wrapper", env=dict(self.env, RUSTC_WRAPPER="unapproved-wrapper"))
        blocked("flags", env=dict(self.env, CARGO_ENCODED_RUSTFLAGS="-Coverflow-checks=no"))
        blocked("toolchain", env=dict(self.env, RUSTC_BOOTSTRAP="1"))
        blocked("profile", env=dict(self.env, CARGO_PROFILE_DEV_OVERFLOW_CHECKS="false"))
        blocked("release", "check", "--release")
        cfg = self.app / ".cargo/config.toml"
        cfg.parent.mkdir()
        cfg.write_bytes(b'[build]\ntarget = "x86_64-unknown-none"\n')
        blocked("config")
        cfg.unlink()
        ancestor = self.app.parent / ".cargo"
        ancestor.mkdir()
        override = ancestor / "config.toml"
        override.write_bytes(b'[build]\ntarget = "x86_64-unknown-none"\n')
        blocked("parent_config")
        override.unlink()
        override = self.app / "rust-toolchain.toml"
        override.write_bytes(b'[toolchain]\nchannel = "stable"\n')
        blocked("local_toolchain")
        override.unlink()
        for name, data in [("build.rs", 'fn main(){std::fs::write("ran",b"bad").unwrap();}'),
                           ("src/main.rs", "#![no_std]\n#![no_main]\n")]:
            file = self.app / name
            file.write_bytes(data.encode())
            blocked(name)
            assert not (self.app / "ran").exists()
            file.unlink()
        self.source(NO + ALLOC + READ)
        blocked("old_alloc", t=None, rule="v0.6")
        self.source(NO + COMMON)
        blocked("old_core", t=None, rule="v0.6")
        self.source(NO + "extern crate alloc as heap;\n" + READ.replace("alloc::", "heap::"))
        self.request(ARM)
        self.source(NO + ALLOC + ATTR + "pub fn probe(x:u8){let _=alloc::boxed::Box::new(x);}")
        d = self.request(ARM, rc=1)
        assert any(r["code"] == "ALLOC" for r in d["diagnostics"])
        for name, text in [
            ("no_main", "#![no_main]\n" + SAFE),
            ("handler", "#[panic_handler] fn stop(_: &core::panic::PanicInfo<'_>)->! { loop{} }\n" + SAFE),
            ("shadow", "mod other{pub mod cmp{pub fn min(x:u8,_:u8)->u8{x+1}}}\nuse other as core;\n"+SAFE),
            ("layout", "struct Opaque(u8);\n" + ATTR + "pub fn probe()->usize{core::mem::size_of::<Opaque>()}"),
            ("allocator", "struct A;\nunsafe impl core::alloc::GlobalAlloc for A {"
             "unsafe fn alloc(&self,_:core::alloc::Layout)->*mut u8{core::ptr::null_mut()} "
             "unsafe fn dealloc(&self,_:*mut u8,_:core::alloc::Layout){}}"
             "#[global_allocator] static HEAP:A=A;\n"+SAFE),
        ]:
            self.source(NO + text)
            blocked(name)
        self.source(NO + ALLOC + 'pub struct D;\nimpl Drop for D {fn drop(&mut self){panic!("drop")}}\n'
                    + ATTR + "pub fn probe(_:alloc::vec::Vec<D>){}")
        p = subprocess.run([self.cli,"check","--rules",V8,"--target",ARM,"--json"], cwd=self.app,
                           env=self.env, capture_output=True, timeout=120)
        assert p.returncode in (1,2) and json.loads(p.stdout)["status"] in ("UNKNOWN","REJECT")
        reasons["drop"] = json.loads(p.stdout)["status"]
        assert reasons["no_main"] == "UNCOVERED_NO_MAIN" and reasons["handler"] == "UNCOVERED_PANIC_HANDLER"
        assert reasons["src/main.rs"] == "UNCOVERED_BOOT_ENTRY"
        emit("blocked", cases=reasons, explicit_alloc="REJECT")

    def races(self):
        self.source(SPLIT)
        original = self.src.read_bytes()
        for phase in ("queued", "beforelock", "locked", "compile", "snapshot", "commit", "prepublish"):
            with gate(self.base, self.env, phase) as (client, reached, arm):
                ws = client.open(self.app, rules=V8, target=ARM)
                key = client.begin(ws)
                reached()
                if phase in ("snapshot", "prepublish"):
                    stamp = self.src.stat()
                    edit = original.replace(b"min(x,7)", b"min(x,8)")
                    assert edit != original and len(edit) == len(original)
                    self.src.write_bytes(edit)
                    os.utime(self.src, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    assert self.src.stat().st_mtime_ns == stamp.st_mtime_ns
                else:
                    client.invalidate(ws, target=X86)
                    client.invalidate(ws, target=ARM)
                arm.unlink()
                denied({-32001, -32800}, client.finish, ws, key)
                assert ws.visible is None
            assert client.counters["published"] == 0
            self.src.write_bytes(original)
            emit("race", phase=phase, published=0)

    def clients(self):
        self.source(SPLIT)
        with Client(self.base, self.env) as client:
            denied({-32602}, client.open, self.app, rules="v0.7")
            denied({-32602}, client.open, self.app, rules="v0.6", target=ARM)
            implicit = client.open(self.app, target=ARM)
            assert implicit.scope["rules"] == V8
            assert verdict(client.check(implicit)) == verdict(self.request(ARM, "check", "--cold", rule=None))
            client.close(implicit)
            denied({-32602}, client.open, self.app, rules=V8, target="target.json")
            denied({-32002}, client.call, "open", dict(root=str(self.app), trusted=False,
                                                        rules=V8, target=ARM))
            ws = client.open(self.app, rules=V8, target=ARM)
            a = client.check(ws)
            assert a["status"] == "PASS" and a["platform"]["triple"] == ARM
            assert verdict(a) == verdict(self.request(ARM, "check", "--cold"))
            assert client.lookup(ws, "query", "meter::probe")["result"]["evidence"] == "verified"
            old = ws.scope
            late = client.begin(ws)
            previous = client.wait(late)
            client.invalidate(ws, target=X86)
            assert not ws.visible
            b = client.check(ws)
            assert b["status"] == "REJECT" and b["platform"]["triple"] == X86
            assert verdict(b) == verdict(self.request(X86, "check", "--cold", rc=1))
            client.invalidate(ws, target=ARM)
            assert not ws.visible
            assert client.check(ws)["snapshot"] == a["snapshot"]
            denied({-32001}, ws.render, late, previous)
            for op in ("query","impact"):
                denied({-32001}, client.call, op, dict(scope=old, symbol="meter::probe", snapshot=a["snapshot"]))
            assert ws.scope["generation"] == 2
            client.close(ws)
        emit("serve", generations=3, old_scope_refused=2, late_refused=True)
        with editor(self.base, self.env, self.app) as ed:
            uri = self.app.as_uri()
            ed.authorize(self.app, False)
            ed.open(self.src, 1)
            ed.save(self.src)
            ed.expect(self.app, "RESTRICTED")
            generations = []
            for target, status in [(ARM,"PASS"),(X86,"REJECT"),(ARM,"PASS")]:
                ed.notify("core/revalidateTrust", dict(uri=uri))
                ed.sync()
                key = ed.trust.pop(uri)
                ed.send(id=key, result=dict(uri=uri, trusted=True, rules=V8, target=target))
                ed.expect(self.app, "STALE")
                ed.save(self.src)
                state = ed.complete(self.app, status)
                assert state["rules"] == V8 and state["target"] == state["platform"]["triple"] == target
                assert state["snapshot"] == (a if target == ARM else b)["snapshot"]
                ref = a if target == ARM else b
                assert state["platform"] == ref["platform"]
                assert state["reasons"] == [{"code": r["code"], "reason": r["reason"]} for r in ref["diagnostics"]]
                generations.append(state["generation"])
            assert generations == sorted(set(generations))
            ed.notify("core/revokeTrust", dict(uri=uri))
            ed.expect(self.app, "RESTRICTED")
            assert not ed.visible(self.app)
        emit("lsp", sequence=["PASS","REJECT","PASS"], revoked=True, generations=generations)

    def host_roundtrip(self):
        self.source(NO + COMMON)
        stamps = {t: self.request(t)["snapshot"] for t in [None, *TARGETS]}
        assert len(set(stamps.values())) == 3
        for t in TARGETS:
            self.stale(t, stamps[None], V8, "meter::probe")
            self.stale(None, stamps[t], V8, "meter::probe")
        with Client(self.base, self.env) as client:
            for t in (None, ARM, X86, None):
                ws = client.open(self.app, rules=V8, target=t)
                assert client.check(ws)["snapshot"] == stamps[t]
                client.close(ws)
        with editor(self.base, self.env, self.app) as ed:
            uri = self.app.as_uri()
            ed.authorize(self.app, False)
            ed.open(self.src, 1)
            for t in (None, ARM, X86, None):
                ed.notify("core/revalidateTrust", dict(uri=uri))
                ed.sync()
                auth = dict(uri=uri, trusted=True, rules=V8)
                if t:
                    auth["target"] = t
                ed.send(id=ed.trust.pop(uri), result=auth)
                ed.expect(self.app, "STALE")
                ed.save(self.src)
                state = ed.complete(self.app, "PASS")
                assert state["snapshot"] == stamps[t] and state.get("target") == t
                assert state["rules"] == V8
        emit("host_roundtrip", stale=8, serve=4, lsp=4)

    def revisions(self):
        def git(*args):
            return invoke(["git","-c","core.autocrlf=false","-c","user.name=Fixture",
                           "-c","user.email=fixture@example.invalid","-c","gc.auto=0",
                           "-c","maintenance.auto=false",*args], self.repo,self.env).decode().strip()
        git("init","-q")
        self.source(SPLIT.replace("x+1","x"))
        git("add","Cargo.toml","crates","examples/starter/Cargo.toml",
            "examples/starter/Cargo.lock","examples/starter/src","examples/starter/tests")
        git("commit","-qm","safe")
        base = git("rev-parse","HEAD")
        self.source(SPLIT)
        git("add","examples/starter/src")
        git("commit","-qm","branch")
        head = git("rev-parse","HEAD")
        for t,rc in [(ARM,0),(X86,1)]:
            d = self.request(t,"diff","--base",base,"--head",head,rc=rc)
            assert d["exit_code"] == rc and d["graph_complete"]
            for side in ("base","head"):
                assert d[side]["tools"]["platform"]["triple"] == t
                assert d[side]["graph"] and d[side]["l2"]["executed"] is False
            emit("diff", target=t, verdict=d["status"], exit=rc)
        # Neither implicit host cfg nor a third, user-supplied target can stand
        # in for the requested bare library. Compare only committed inputs.
        d = self.request("custom.json", "diff", "--base", base, "--head", head, rc=2)
        assert d["status"] == "INCOMPARABLE" and not d["records"] and not d["graph_complete"]
        emit("diff_refused", reason=d["incomplete"])

    def conditional(self):
        self.source(NO + SAFE)
        original = self.manifest.read_text()
        baseline = self.request(ARM)
        try:
            self.manifest.write_text(original.replace("[dependencies]",
                """[target.'cfg(target_os = "none")'.dependencies]"""), newline="\n")
            for t in TARGETS:
                d = self.request(t)
                assert d["status"] == "PASS" and d["platform"]["graph"] != baseline["platform"]["graph"]
            self.stale(ARM, baseline["snapshot"], V8, "meter::probe")
            emit("filtered_graph", targets=2, stale=2)
        finally:
            self.manifest.write_text(original,newline="\n")


def main():
    assert __debug__
    with tempfile.TemporaryDirectory() as folder:
        trial = Trial(Path(folder).resolve())
        trial.versions()
        trial.matrix()
        trial.switch()
        trial.negatives()
        trial.conditional()
        trial.clients()
        trial.revisions()
        trial.races()
        trial.host_roundtrip()
        emit("complete", build_cells=4, negatives=4)


if __name__ == "__main__":
    main()
