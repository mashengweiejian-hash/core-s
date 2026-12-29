"""Public stable-AST integration gate. Only run in an isolated offline fixture."""
import json
import os
import subprocess
import tempfile
from itertools import permutations
from pathlib import Path

from check_bare import ARM, X86, NO, SAFE, Trial, invoke, sha
from check_lsp import editor
from check_session import denied
from session_client import Client

SOFT = "aarch64-unknown-none-softfloat"
TARGETS = ARM, SOFT, X86
RULE = "v1.0"
ATTR = '#[cfg_attr(feature = "proof", core_contracts::contract(no_alloc, no_panic))]\n'
LIB = NO + ATTR + "pub fn step(value: u8) -> u8 { value }\n"
ALLOC = NO + "extern crate alloc;\n" + ATTR + "pub fn step(v: &alloc::vec::Vec<u8>) -> usize { v.len() }\n"
STABLE = '[toolchain]\nchannel = "stable"\n'
BIN = '#![no_std]\n#![no_main]\ncompile_error!("unselected binary");\n'


def record(test, **row):
    print("G1-V10", json.dumps(dict(test=test, **row), sort_keys=True, separators=(",", ":")), flush=True)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def summary(doc):
    return (doc.get("status"), doc.get("stage"), doc.get("incomplete"),
            [(x.get("code"), x.get("reason")) for x in doc.get("diagnostics", [])][:5])


class Gate:
    def __init__(self, tmp):
        self.tmp = tmp
        self.trial = Trial(tmp)
        self.repo = self.trial.repo
        self.root = self.repo / "examples/combined"
        self.env = dict(self.trial.env, RUSTUP_AUTO_INSTALL="0")
        self.root.mkdir()
        self.src = self.root / "logic/src/lib.rs"
        self.config = self.root / "rust-toolchain.toml"
        self.other = self.root / "other/src/lib.rs"
        self.version = invoke(["rustc", "-vV"], self.root, self.env).decode().split("release: ")[1].splitlines()[0]
        write(self.root / "Cargo.toml", '[workspace]\nresolver="2"\nmembers=["boot","logic","other"]\n'
              '[profile.dev]\npanic="abort"\noverflow-checks=true\n')
        for pkg in ("logic", "other", "boot"):
            data = f'[package]\nname="{pkg}"\nversion="0.1.0"\nedition="2021"\npublish=false\n'
            if pkg != "boot":
                data += ('[features]\nproof=["dep:core-contracts"]\nreview=["proof"]\n'
                         '[dependencies]\ncore-contracts={path="../../../crates/core-contracts",optional=true}\n')
                write(self.root / pkg / "src/lib.rs", LIB)
            if pkg != "other":
                write(self.root / pkg / "src/main.rs", BIN)
            write(self.root / pkg / "Cargo.toml", data)
        invoke(["cargo", "generate-lockfile", "--offline"], self.root, self.env)

    def call(self, *cmd, target=ARM, pkg="logic", flags="proof", lib=True, rc=0, env=None):
        args = [self.trial.cli, *(cmd or ["check"]), "--rules", RULE, "--json", "--target", target]
        if pkg:
            args += ["-p", pkg]
        if lib:
            args += ["--lib"]
        if flags:
            args += ["--features", flags]
        p = subprocess.run(args, cwd=self.root, env=env or self.env, capture_output=True, timeout=180)
        assert p.stdout and not p.stderr, ("unexpected channel", p.returncode)
        doc = json.loads(p.stdout)
        if rc is None:
            assert p.returncode in (1, 2, 3) and doc["status"] not in ("PASS", "CONDITIONAL"), summary(doc)
        else:
            assert p.returncode == rc, (cmd[:1], pkg, target, flags, p.returncode, rc, summary(doc))
        return doc

    def compile(self, cmd, target, flags="proof", *, unconditional_sdk=False):
        args = ["cargo", cmd, "--frozen", "-p", "logic", "--lib", "--target", target, "--message-format=json"]
        if flags:
            args.extend(["--features", flags])
        data = invoke(args, self.root, self.env)
        events = [row for row in map(json.loads, data.splitlines()) if row["reason"] == "compiler-artifact"]
        assert not any("bin" in e["target"]["kind"] for e in events)
        [unit] = [e for e in events if e["target"]["name"] == "logic"]
        assert unit["target"]["kind"] == ["lib"] and Path(unit["target"]["src_path"]).resolve() == self.src
        out = self.root / "target"
        ext = ".rlib" if cmd == "build" else ".rmeta"
        files = [Path(f) for f in unit["filenames"] if f.endswith(ext)]
        assert files and all(p.resolve().is_relative_to(out / target) for p in files)
        host = {e["target"]["name"]: e for e in events if e["target"]["name"] in ("core_contracts", "core_spec")}
        if flags or unconditional_sdk:
            assert set(host) == {"core_contracts", "core_spec"}
            assert host["core_contracts"]["target"]["kind"] == ["proc-macro"]
            assert all(Path(f).resolve().is_relative_to(out / "debug") for e in host.values() for f in e["filenames"])
        else:
            assert not host
        assert all(f.is_file() and f.stat().st_size for f in files)
        assert unit["profile"]["overflow_checks"] is True
        assert all(f.resolve().is_relative_to(out / target / "debug") for f in files)
        return dict(unit=sha(files[0]), features=sorted(unit["features"]),
                    host={name: [sha(Path(f)) for f in row["filenames"]] for name, row in host.items()})

    def matrix(self):
        for target in TARGETS:
            for kind, text in (("core", LIB), ("alloc", ALLOC)):
                write(self.src, text)
                check = self.compile("check", target)
                build = self.compile("build", target)
                d = self.call("check", "--cold", target=target)
                p = d["platform"]
                c = d["coverage"]
                scope = c["scope"]
                assert p["triple"] == target and p["abi"] == ("softfloat" if target == SOFT else "")
                assert p["pointer_width"] == 64 and p["endian"] == "little" and p["panic"] == "abort"
                assert p["overflow_checks"] and p["cfg"] and p["toolchain"] and p["graph"]
                assert p["target_units"] == ["logic"] and {"core_contracts", "core_spec"} <= set(p["host_sdk"])
                assert scope == p["scope"] and scope["selected"]["package"] == "logic" and not scope["workspace_complete"]
                omitted = {(x["target"]["package"], x["target"]["kind"][0]) for x in scope["uncovered"]}
                assert omitted == {("boot", "bin"), ("logic", "bin"), ("other", "lib")}
                assert d["rules"] == RULE and d["status"] == "PASS" and c["V"] == c["R"] == 1
                assert d["l2"]["executed"] is False and c["complete"]
                assert check["features"] == build["features"] == sorted(scope["features"])
                assert "proof" in check["features"]
                warm = self.call(target=target)
                for field in ("snapshot", "coverage", "platform", "rules", "l2", "roots"):
                    assert warm[field] == d[field], field
                write(self.src, NO + ("extern crate alloc;\n" if kind == "alloc" else "") + ATTR +
                      "pub fn step(value: u8) -> u8 { value + 1 }\n")
                bad = self.call(target=target, rc=1)
                assert bad["coverage"]["F"] == 1 and bad["status"] == "REJECT"
                assert any(x["reason"] == "OVERFLOW" for x in bad["diagnostics"])
                write(self.src, text)
                assert self.call(target=target)["snapshot"] == d["snapshot"]
                record("cell", target=target, mode=kind, check=check, build=build, graph=p["graph"],
                       abi=p["abi"], libraries=p["libraries"], toolchain=p["toolchain"], cfg=p["cfg"],
                       snapshot=d["snapshot"], source=sha(self.src), V=c["V"], bins=0, executed=False,
                       counterexample="OVERFLOW", F=1, restored=True, scope=scope)
        write(self.src, LIB)
        for target in TARGETS:
            stats = self.call("check", "--stats", "--preview-stats", target=target)
            assert not stats["preview_cache"] and stats["l2"]["executed"] is False
            for args in (("verify", "logic::step", "--seed", "1"), ("replay", "ce_" + "0"*64)):
                doc = self.call(*args, target=target, rc=None)
                assert doc["l2"]["executed"] is False
        record("L2", executed=False, requests=6, previews=3)

    def configs(self):
        parent = self.root.parent / "rust-toolchain.toml"
        exact = STABLE.replace("stable", self.version)
        none = self.call()
        write(parent, exact)
        ancestor = self.call()
        write(self.config, STABLE)
        both = self.call()
        parent.unlink()
        root = self.call()
        assert len({d["snapshot"] for d in (none, ancestor, both, root)}) == 4
        for profile in ("minimal", "default"):
            write(self.config, STABLE + f'profile="{profile}"\ntargets=["thumbv7em-none-eabi","{X86}"]\n')
            accepted = self.call(target=SOFT)
            assert accepted["platform"]["triple"] == SOFT and accepted["platform"]["libraries"]
        for bad in ('profile="complete"', 'components=["rustfmt"]', 'targets=[]', 'targets=["bad-target-name"]',
                    'profile=false', 'targets=[true]', 'targets="x86_64-unknown-none"'):
            write(self.config, STABLE + bad + "\n")
            self.call(rc=2)
        write(self.config, STABLE)
        root = self.call()
        saved = self.config.stat()
        write(self.config, STABLE.replace("stable", "beta  "))
        os.utime(self.config, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        assert saved.st_size == self.config.stat().st_size and saved.st_mtime_ns == self.config.stat().st_mtime_ns
        self.call(rc=2)
        write(self.config, STABLE)
        self.stale(root["snapshot"])
        for content in [STABLE.replace("stable", "1.0.0"), STABLE.replace("stable", "nightly"),
                        STABLE+"unknown = true\n", "[broken", STABLE+'path = "other"\n',
                        STABLE+'channel = "stable"\n']:
            write(self.config, content)
            assert any(d["reason"] == "TOOLCHAIN_OVERRIDE" for d in self.call(rc=2)["diagnostics"])
        write(self.config, STABLE)
        write(parent, '[toolchain]\nchannel="nightly"\n')
        self.call(rc=2)
        parent.unlink()
        marker = self.tmp / "attempt"
        trap = self.tmp / ("sentinel.cmd" if os.name == "nt" else "sentinel")
        write(trap, ('@echo off\necho called > "%~dp0attempt"\nexit /b 90\n' if os.name == "nt"
                     else '#!/bin/sh\necho called > "$(dirname "$0")/attempt"\nexit 90\n'))
        trap.chmod(0o700)
        for key, value in [("RUSTUP_TOOLCHAIN", "nightly"), ("RUSTC_WRAPPER", str(trap)),
                           ("CARGO", str(trap)), ("RUSTC", str(trap))]:
            self.call(rc=2, env=dict(self.env, **{key: value}))
        if os.name != "nt":
            self.config.rename(parent)
            self.config.symlink_to(parent)
            self.call(rc=2)
            self.config.unlink()
            parent.rename(self.config)
        assert not marker.exists()
        record("declarations", accepted=4, hints=2, invalid_hints=7, override_refused=True, restored_stale=True, sentinel_runs=0)

    def stale(self, snapshot, **kwargs):
        for command in ("query", "impact"):
            doc = self.call(command, "logic::step", "--snapshot", snapshot, rc=2, **kwargs)
            assert doc["status"] == "STALE" and not doc.get("roots") and not doc.get("result")

    def selection(self):
        for params in (dict(pkg=None), dict(lib=False), dict(pkg=None, lib=False, flags=""),
                       dict(pkg="missing"), dict(pkg="boot", flags="")):
            self.call(rc=None, **params)
        manifest = self.root / "Cargo.toml"
        original = manifest.read_text()
        write(manifest, original.replace('"boot","logic","other"', '"other","logic","boot"'))
        for name in ("other", "logic"):
            scope = self.call(pkg=name)["coverage"]["scope"]
            assert scope["selected"]["package"] == name and scope["workspace_complete"] is False
            assert {x["target"]["package"] for x in scope["uncovered"]
                    if x["target"]["kind"] == ["bin"]} == {"boot", "logic"}
        write(manifest, original)
        self.compile("check", ARM, "")
        off = self.call(flags="", rc=2)
        assert off["coverage"]["R"] == 0 and not off["platform"]["host_sdk"]
        on = self.call(flags="review")
        assert on["coverage"]["V"] == 1 and "proof" in on["coverage"]["scope"]["features"]
        self.stale(on["snapshot"], flags="")
        self.stale(on["snapshot"], flags="review", pkg="other")
        assert self.call(flags="", rc=2)["coverage"]["R"] == 0
        write(self.src, LIB.replace("{ value }", "{ value + 1 }"))
        failed = self.call(rc=1)
        assert failed["coverage"]["F"] == 1 and any(x["reason"]=="OVERFLOW" for x in failed["diagnostics"])
        for bad in (LIB.replace(ATTR, ATTR+ATTR), LIB.replace('feature = "proof"', 'any(feature = "proof")'),
                    LIB.replace(ATTR, 'mod core_contracts {}\n'+ATTR), LIB.replace(NO, NO+"#![no_main]\n")):
            write(self.src, bad)
            self.call(rc=None)
        write(self.src, LIB)
        member = self.root / "logic/Cargo.toml"
        before = member.read_text()
        write(member, before + '[[bin]]\nname="shared"\npath="src/lib.rs"\n')
        self.call(rc=None)
        write(member, before)
        build = self.root / "logic/build.rs"
        write(build, 'fn main(){std::fs::write("ran", b"1").unwrap();}\n')
        refused = self.call(rc=2)
        assert any(d["reason"] == "UNAPPROVED_BUILD" for d in refused["diagnostics"])
        assert not (build.parent / "ran").exists()
        build.unlink()
        assert self.call()["coverage"]["V"] == 1
        record("selection", roots=[0,1,0], violation=1, build_runs=0, stale=4, reordered=2)

    def comparisons(self):
        def git(*args):
            return invoke(["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
                           "-c", "user.email=fixture@example.invalid", "-c", "gc.auto=0",
                           "-c", "maintenance.auto=false", *args], self.repo, self.env).decode().strip()

        git("init", "-q")
        git("add", "Cargo.toml", "crates", "examples/combined/Cargo.toml", "examples/combined/Cargo.lock",
            "examples/combined/rust-toolchain.toml", "examples/combined/logic", "examples/combined/other",
            "examples/combined/boot")
        git("commit", "-qm", "bounded")
        base = git("rev-parse", "HEAD")
        write(self.src, LIB.replace("{ value }", "{ value + 1 }"))
        git("add", "examples/combined/logic/src/lib.rs")
        git("commit", "-qm", "overflow")
        head = git("rev-parse", "HEAD")
        write(self.src, LIB)
        for t, pkg, features, rc in [(ARM,"logic","proof",1), (SOFT,"logic","review",1),
                                      (X86,"other","proof",0), (ARM,"logic","proof",1)]:
            d = self.call("diff", "--base", base, "--head", head, target=t, pkg=pkg, flags=features, rc=rc)
            assert not d["includes_uncommitted"] and d["exit_code"] == rc
            for side in ["base","head"]:
                s = d[side]
                assert s["tools"]["platform"]["triple"] == t and s["l2"]["executed"] is False
                assert s["coverage"]["scope"]["selected"]["package"] == pkg
                assert features in s["coverage"]["scope"]["features"]
        record("diff", commits=2, comparisons=4, uncommitted=False)

    def live(self):
        def selection(pkg, flags):
            return dict(package=pkg, lib=True, features=flags)

        initial = selection("logic", "proof")
        with Client(self.tmp, self.env) as client:
            ws = client.open(self.root, rules=RULE, target=ARM, receipts=True, library=initial)
            a = client.check(ws)
            assert a["coverage"]["V"] == 1
            assert a["coverage"] == self.call()["coverage"]
            old = ws.scope
            late = client.begin(ws)
            previous = client.wait(late)
            for t in (SOFT, X86, ARM):
                client.invalidate(ws, target=t)
                assert not ws.visible
                current = client.check(ws)
                assert current["platform"]["triple"] == t and current["coverage"]["V"] == 1
                reference = self.call(target=t)
                assert current["snapshot"] == reference["snapshot"]
                assert current["coverage"] == reference["coverage"]
            assert current["snapshot"] == a["snapshot"]
            denied({-32001}, ws.render, late, previous)
            for op in ("query","impact"):
                denied({-32001}, client.call, op, dict(scope=old, symbol="logic::step", snapshot=a["snapshot"]))
            client.close(ws)
            for pkg, feature in [("other", "review"), ("logic", "proof")]:
                ws = client.open(self.root, rules=RULE, target=ARM, receipts=True, library=selection(pkg,feature))
                d = client.check(ws)
                assert d["coverage"]["scope"]["selected"]["package"] == pkg
                assert feature in d["coverage"]["scope"]["features"]
                client.close(ws)
            denied({-32602}, client.open, self.root, rules="v0.8", target=SOFT)
            denied({-32602}, client.open, self.root, rules="v0.8", target=ARM, receipts=True, library=initial)
        record("serve", late_refused=True, old_scope_refused=2, transitions=5)
        with editor(self.tmp, self.env, self.root) as ed:
            uri = self.root.as_uri()
            ed.authorize(self.root, False)
            ed.open(self.src, 1)
            ed.save(self.src, root=self.root)
            ed.expect(self.root, "RESTRICTED")
            generations, replies = [], []
            for target, pkg, flag in [(ARM,"logic","proof"), (SOFT,"logic","review"),
                                       (X86,"other","proof"), (ARM,"logic","proof")]:
                ed.notify("core/revalidateTrust", dict(uri=uri))
                ed.sync()
                lib = selection(pkg,flag)
                ed.send(id=ed.trust.pop(uri), result=dict(uri=uri, trusted=True, rules=RULE,
                        target=target, evidence="core.agent.v3", display_target=target, library=lib))
                ed.expect(self.root, "STALE")
                assert not ed.visible(self.root)
                ed.save(self.src, root=self.root)
                state = ed.complete(self.root, "PASS")
                assert state["rules"] == RULE and state["target"] == target and state["library"] == lib
                assert state["coverage"]["scope"]["selected"]["package"] == pkg
                assert flag in state["coverage"]["scope"]["features"]
                reference = self.call(target=target, pkg=pkg, flags=flag)
                assert state["snapshot"] == reference["snapshot"]
                assert state["coverage"] == reference["coverage"]
                generations.append(state["generation"])
                replies.append(state)
            assert generations == sorted(set(generations))
            ed.notify("core/revokeTrust", dict(uri=uri))
            ed.expect(self.root, "RESTRICTED")
            assert not ed.visible(self.root)
        record("lsp", generations=generations, revoked=True)
        subprocess.run(["node", Path(__file__).parent / "vscode/library.js"],
                       input=json.dumps(replies).encode(), check=True, timeout=30)
        record("editor", receipts=len(replies), mismatches_refused=True)

    def cross(self):
        t = self.trial
        t.source(NO + SAFE)
        ids = [(r, target) for r in ("v0.8", RULE) for target in TARGETS if r == RULE or target != SOFT]
        snapshots = {(r,k):t.request(k, rule=r)["snapshot"] for r,k in ids}
        assert len(set(snapshots.values())) == 5
        for old,(rule,target) in permutations(ids,2):
            t.stale(target, snapshots[old], rule, "meter::probe")
        t.request(SOFT, rule="v0.8", rc=2)
        assert t.request(ARM, rule=None)["snapshot"] == snapshots["v0.8", ARM]
        self.call(target="custom.json", rc=2)
        self.call("check", "--release", rc=2)
        for rule in ["v0.7","v0.9"]:
            d=t.request(ARM, rule=rule, rc=3)
            assert "rules" not in d and d["diagnostics"][0]["reason"]=="BAD_RULES"
        record("cross", stale=40, denied=["v0.7","v0.9"], softfloat_v08=False)


if __name__ == "__main__":
    assert __debug__ and os.environ.get("CARGO_NET_OFFLINE") == "true"
    with tempfile.TemporaryDirectory() as scratch:
        g = Gate(Path(scratch).resolve())
        g.configs()
        g.matrix()
        g.selection()
        g.comparisons()
        g.live()
        g.cross()
    record("complete", cells=6, stale=40, tools_installed_by_checker=0)
