from collections import Counter
from itertools import permutations
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from check_bare import Client, denied, editor, NO, SAFE, ARM, X86
from check_library import Gate, SOFT, STABLE, write, LIB
from check_sdk import archived_inputs, archived_sdk
from e2e import Trial
from published import published, digest

REJECTED = ("v0.1", "v0.2", "v0.3", "v0.4", "v0.5", "v0.6", "v0.7", "v0.9", "future")
V8, NEXT = "v0.8", "v1.0"
COMMANDS = {"check": [], "query": ["meter::spend"], "impact": ["meter::spend"],
            "verify": ["meter::spend"], "replay": ["ce_" + "0" * 64],
            "init": [], "doctor": [], "diff": ["--base", "HEAD"]}


def emit(case, **data):
    print("G3-RECORD", json.dumps(dict(case=case, **data), sort_keys=True), flush=True)


def invoke(exe, cwd, env, *args, rc=3):
    p = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, timeout=120)
    assert p.returncode == rc and p.stdout and not p.stderr, (args[0], p.returncode)
    return json.loads(p.stdout)


def tree(root):
    return {str(p.relative_to(root)): digest(p.read_bytes()) if p.is_file() else None
            for p in root.rglob("*")}


def rejection(base, cli, old):
    root = base / "empty"
    root.mkdir()
    trap = root / "tools"
    trap.mkdir()
    env = dict(os.environ, PATH=str(trap), CARGO_HOME=str(root / "cargo"),
               CARGO_TARGET_DIR=str(root / "target"), HOME=str(root), USERPROFILE=str(root))
    for tool in ("cargo", "rustc", "rustup"):
        marker = trap / (tool + (".cmd" if os.name == "nt" else ""))
        marker.write_text("@echo unexpected>ran\n" if os.name == "nt" else "#!/bin/sh\necho unexpected >ran\n")
        marker.chmod(0o700)
    before = tree(root)
    for op, args in COMMANDS.items():
        for bad in [*[["--rules", r] for r in REJECTED], ["--rules"], ["--rules", V8, "--rules", NEXT]]:
            doc = invoke(cli, root, env, op, *args, "--json", *bad)
            assert doc["status"] == "ERROR" and not {"snapshot", "rules", "cache", "result"} & doc.keys()
            reason = doc["incomplete"][0] if op == "diff" else doc["diagnostics"][0]["reason"]
            if len(bad) == 2:
                assert reason == "BAD_RULES", (op, bad, reason)
            else:
                assert reason == ("DIFF_ARGUMENT" if op == "diff" else
                                  "MISSING_VALUE" if len(bad) == 1 else "BAD_ARGUMENT"), (op, reason)
            assert tree(root) == before
    invalid = ["diff", "--json", "--rules", V8]
    a, b = [invoke(tool, root, env, *invalid) for tool in (old, cli)]
    assert a.pop("rules") == V8 and a == b and b["incomplete"] == ["DIFF_ARGUMENT"]
    assert b["schema"] == "core.diff.v1" and tree(root) == before
    # A valid request outside a repository fails only after negotiation.
    runtime = subprocess.run([old, *invalid, "--base", "HEAD"], cwd=root, capture_output=True)
    ref = json.loads(runtime.stdout)
    current = invoke(cli, root, os.environ, *invalid, "--base", "HEAD", rc=runtime.returncode)
    assert runtime.returncode in (2, 3) and current == ref and current["rules"] == V8
    emit("arguments", operations=list(COMMANDS), bad_rules=len(REJECTED)*len(COMMANDS),
         other_errors=2*len(COMMANDS), writes=0, tools=0, diff_before=V8, diff_after="absent",
         runtime=runtime.returncode)


def stage(folder, binary, rule):
    folder.mkdir()
    trial = Trial(folder, "starter", rule)
    if rule != NEXT:
        archived_inputs(trial.work)
    trial.env.update(PATH=str(binary.parent) + os.pathsep + trial.env["PATH"],
                     HOME=str(folder), USERPROFILE=str(folder),
                     CARGO_HOME=os.environ.get("CARGO_HOME", str(Path.home()/".cargo")),
                     RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home()/".rustup")))
    assert Path(shutil.which("cargo-core", path=trial.env["PATH"])).samefile(binary)
    return trial


def migrate(base, cli, old):
    history = base / "history"
    historical = stage(history, old, "v0.6")
    historical.src.write_bytes(historical.faults()[3].encode())
    failure = historical.verify(rc=1)
    case = failure["l2"]["ce_id"]
    record, = (history / "target/core/v1").glob("*/counterexamples/" + case + ".json")
    original = record.read_bytes()
    assert case == "ce_" + digest(original) and json.loads(original)["snapshot"] == failure["snapshot"]
    assert historical.core("replay", case, rc=1)["l2"]["reproduced"]
    try:
        # Change the binding itself, not insignificant JSON whitespace.
        identity = json.loads(original)["identity"].encode()
        assert original.count(identity) == 1
        modified = original.replace(identity, (b"0" if identity[:1] != b"0" else b"1") + identity[1:])
        assert len(modified) == len(original) and digest(modified) != digest(original)
        record.write_bytes(modified)
        bad = historical.core("replay", case, rc=2)
        assert bad["l2"]["reason"] == "INVALID_RECORD" and "attempts" not in bad["l2"]
    finally:
        record.write_bytes(original)
    alias = "ce_" + digest(modified)
    with record.with_name(alias + ".json").open("xb") as out:
        out.write(modified)
    changed = historical.core("replay", alias, rc=2)["l2"]
    assert changed["reason"] == "REPLAY_BINDING_CHANGED" and "attempts" not in changed
    store = history / "target/core/v1"
    untouched = tree(store)
    bad = invoke(cli, historical.work, historical.env, "replay", case, "--rules", "v0.6", "--json")
    assert bad["diagnostics"][0]["reason"] == "BAD_RULES" and "rules" not in bad
    results = []
    for tag, tool, rule in (("published", old, V8), ("candidate", cli, V8),
                            ("upgrade", cli, NEXT), ("rollback", old, V8)):
        t = stage(base / tag, tool, rule)
        d = t.core("check", "--cold", "--stats")
        assert d["status"] == "PASS" and d["rules"] == rule and d["snapshot"].startswith("s_")
        assert not (d.get("cache") or {}).get("reused")
        results.append({k: d[k] for k in ("rules", "status", "coverage", "diagnostics")})
    assert results[0] == results[1] == results[3] and untouched == tree(store)
    emit("rollback", replay=case, tamper="INVALID_RECORD", rebound=changed["reason"], cold=4, rules=[r["rules"] for r in results],
         restored=True, old_store_unchanged=True)


def cross(g, old):
    t = g.trial
    t.source(NO + SAFE)
    cells = [(r, k) for r in (V8, NEXT) for k in (ARM, X86, SOFT) if r == NEXT or k != SOFT]
    def grid(ids):
        totals = Counter()
        snapshots = {}
        for r, k in ids:
            d = t.request(k, "check", "--stats", rule=r)
            assert d["status"] == "PASS" and d["rules"] == r
            snapshots[r, k] = d["snapshot"]
            for op in ("query", "impact"):
                hit = t.request(k, op, "meter::probe", "--snapshot", d["snapshot"], "--stats", rule=r)
                assert hit["status"] == "PASS" and hit["snapshot"] == d["snapshot"] and hit["result"]
                assert hit["cache"]["reused"] and hit["cache"]["read"] == "same"
        assert len(set(snapshots.values())) == len(ids)
        for a, b in permutations(ids, 2):
            t.stale(b[1], snapshots[a], b[0], "meter::probe")
            totals["rule" if a[1] == b[1] else "target" if a[0] == b[0] else "both"] += 2
        return totals
    bare, host = grid(cells), grid([(V8, None), (NEXT, None)])
    assert bare == dict(rule=8, target=16, both=16) and host == dict(rule=4)
    candidate = t.cli
    with archived_sdk(t.app):
        x = t.request(SOFT, rule=V8, rc=2)
        t.cli = old
        try:
            y = t.request(SOFT, rule=V8, rc=2)
        finally:
            t.cli = candidate
    assert x["status"] == y["status"] == "UNKNOWN" and x["diagnostics"] == y["diagnostics"]
    emit("identities", bare=bare, host=host, hits=14, soft_rejected=True)


def invalidate(g):
    def positive():
        d = g.call("check", "--stats")
        assert d["coverage"]["V"] == 1
        return d["snapshot"]
    def blocked(snapshot, **params):
        g.stale(snapshot, **params)
    cases = []
    for key, params in (("package", dict(pkg="other")), ("feature", dict(flags="review"))):
        previous = positive()
        blocked(previous, **params)
        d = g.call("check", "--stats", **params)
        assert d["snapshot"] != previous and not (d.get("cache") or {}).get("reused")
        cases.append(key)
    sdk = g.repo / "crates/core-spec/src/lib.rs"
    for key, path, data in (("toolchain", g.config, STABLE + "# bound\n"),
                            ("source", g.src, LIB + "\n"), ("sdk", sdk, sdk.read_text() + "\n")):
        prior = path.read_bytes() if path.exists() else None
        previous = positive()
        try:
            write(path, data)
            blocked(previous)
            d = g.call("check", "--stats", rc=None if key == "sdk" else 0)
            assert d.get("snapshot") != previous and not (d.get("cache") or {}).get("reused")
            if key == "sdk":
                assert any(k["reason"] == "MACRO_CONTENT_MISMATCH" for k in d["diagnostics"])
        finally:
            if prior is None:
                path.unlink()
            else:
                path.write_bytes(prior)
        cases.append(key)
    previous = positive()
    g.trial.lab.install({}, build={})
    blocked(previous)
    fresh = g.call("check", "--stats")
    assert fresh["snapshot"] != previous and not (fresh.get("cache") or {}).get("reused")
    emit("invalidation", changes=cases+["policy"], refused=12)


def clients(g, old):
    library = dict(package="logic", lib=True, features="proof")
    with Client(g.tmp, g.env) as client:
        for r in REJECTED:
            denied({-32602}, client.open, g.root, rules=r)
        denied({-32602}, client.open, g.root, rules=NEXT, target=ARM, library=library)
        denied({-32602}, client.open, g.root, rules=V8, target=ARM, receipts=True, library=library)
    with editor(g.tmp, g.env, g.root, receipts=False) as ed:
        uri = g.root.as_uri()
        for i, r in enumerate((*REJECTED, NEXT)):
            if i:
                ed.notify("core/revalidateTrust", dict(uri=uri))
                ed.sync()
            ed.send(id=ed.trust.pop(uri), result=dict(uri=uri, trusted=True, rules=r,
                    target=ARM, evidence="core.agent.v3", display_target=ARM, library=library)
                    if r == NEXT else dict(uri=uri, trusted=True, rules=r))
            ed.expect(g.root, "RESTRICTED")
    args = ["check", "--rules", NEXT, "-p", "logic", "--lib", "--target", ARM, "--json"]
    d = invoke(old, g.root, g.env, *args)
    assert d["diagnostics"][0]["reason"] == "BAD_RULES" and "rules" not in d
    d = invoke(g.trial.cli, g.root, g.env, *args, "--schema", "core.agent.v2")
    assert d["diagnostics"][0]["reason"] == "PACKAGE_SELECTION" and "rules" not in d
    emit("clients", session=len(REJECTED), lsp=len(REJECTED), old_cli=True, v2=True, missing_receipts=True)


def main():
    assert __debug__ and os.environ["CARGO_NET_OFFLINE"] == "true"
    with tempfile.TemporaryDirectory(prefix="migration-") as tmp:
        base = Path(tmp).resolve()
        cli = Path(shutil.which("cargo-core")).resolve(strict=True)
        old = published(base)
        assert digest(cli.read_bytes()) != digest(old.read_bytes())
        for tool in (cli, old):
            version = subprocess.check_output([tool, "--version"], cwd=base).decode().strip()
            if tool == old:
                assert version.startswith("cargo-core 0.8.0 (rules v0.8 default")
            else:
                assert version == "cargo-core 1.0.0 (rules v1.0 default, v0.8 opt-in)"
            emit("version", published=tool == old, version=version, binary=digest(tool.read_bytes()))
        rejection(base, cli, old)
        migrate(base, cli, old)
        g = Gate(base)
        cross(g, old)
        clients(g, old)
        invalidate(g)
    emit("complete", rc=0, external_calls=0)


if __name__ == "__main__":
    main()
