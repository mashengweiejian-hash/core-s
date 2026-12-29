"""Offline M5 wire checks. Every live receipt comes from the selected cargo-core."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

from check_diff import BROKER, files
from e2e import ROOT, Trial
from v04.mixed.lab import encode, snapshot

SAFE = "#[core_contracts::contract(no_alloc,no_panic)]\n"


def relation(*names, source="meter::old", propagate=False):
    return "\n".join(f'[[workspace.metadata.core.replacements]]\nfrom="{source}"\nto="{name}"\n'
                     f'propagate={str(propagate).lower()}\n' for name in names)


def replace(symbol="meter::safe", path="crate::safe", args=("x",), prop=False, state="UNVERIFIED"):
    return dict(symbol=symbol, call_path=path, arguments=list(args), propagate=prop,
                kind="replace", guarantees=["no_alloc", "no_panic"], behavior=state)


RULE = "v0.8"
RUN = "meter::run"
CALLER = "meter::outer"
SPEND = "meter::spend"
GOOD = "meter::good"
VERSIONS = (1, 2, 3)
# Previously approved names must lose visibility when a function or a
# containing module becomes private, including in callers and query edges.
STALE_GRANTS = ["meter::private_0", "meter::private_1", "meter::private_0_0",
                "meter::private_1_0", "meter::private_module::inside"]
GRANT = dict(symbols=[RUN, CALLER, SPEND, GOOD, *STALE_GRANTS], bindings=["meter", "amount"],
             paths=["crate::good"], terminals=[], numeric_actions=False)


def onboarding(t, base):
    # Invoke the binary directly, never Cargo inside the inspected directory.
    app = base / "new"
    (app / "src").mkdir(parents=True)
    src = app / "src/lib.rs"
    src.write_bytes(b"pub const fn plain(x: u8) -> u8 { x }\n")
    manifest = app / "Cargo.toml"
    content = b'[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n'
    manifest.write_bytes(content)
    sdk = base / "crates/core-contracts"

    def invoke(command, *args, rule=RULE, rc=0):
        p = subprocess.run([shutil.which("cargo-core"), command, "--rules", rule,
                            "--sdk", sdk, "--json", "--schema", "core.agent.v3", *args],
                           cwd=app, env=t.env, capture_output=True, timeout=30)
        doc = json.loads(p.stdout)
        assert doc["exit_code"] == p.returncode == rc, (command, doc.get("blockers"))
        assert doc["schema"] == "core.agent.v3" and doc["rules"] == rule
        assert doc["command"] == command and not doc["executed"] and doc["certified"] == 0
        return doc

    before = files(app)
    doctor = invoke("doctor")
    assert doctor["status"] == "INSPECTED" and not doctor["toolchain"]["probed"]
    assert doctor["recommendation"]["symbol"] == "sample::plain"
    plan = invoke("init")
    assert plan["status"] == "PREVIEW" and "core-contracts" in plan["patch"]
    old = invoke("init", rule="v1.0")
    assert old["patch"] == plan["patch"] and old["plan_sha256"] != plan["plan_sha256"]
    assert before == files(app)
    blocked = invoke("init", "--apply", "--expect", old["plan_sha256"], rc=2)
    assert blocked["blockers"] == ["STALE_PLAN"] and before == files(app)
    args = ["--apply", "--expect", plan["plan_sha256"]]
    manifest.write_bytes(content + b"# concurrent edit\n")
    edited = files(app)
    assert invoke("init", *args, rc=2)["blockers"] == ["STALE_PLAN"]
    assert edited == files(app)
    manifest.write_bytes(content)
    assert invoke("init", *args)["status"] == "APPLIED"
    assert manifest.read_bytes() == content + plan["patch"].encode()
    after = files(app)
    assert set(after) == set(before) and after[src.relative_to(app)] == before[src.relative_to(app)]
    assert invoke("init", "--apply")["status"] == "UNCHANGED"
    assert invoke("init")["patch"] == "" and invoke("doctor")["sdk"]["configured"]
    assert after == files(app)
    # The operator rolls back only the exact installed manifest. Never clobber a later edit.
    assert manifest.read_bytes() == content + plan["patch"].encode()
    manifest.write_bytes(content)
    rolled = files(app)
    assert set(rolled) == set(before)
    assert {k: v[1] for k, v in rolled.items()} == {k: v[1] for k, v in before.items()}
    assert invoke("init")["plan_sha256"] == plan["plan_sha256"]
    assert files(app) == rolled
    print("onboarding: zero preview writes, stale plans refused, idempotent apply, byte rollback", flush=True)


def broker(directory, env, args, child):
    sink = io.StringIO()
    with contextlib.chdir(directory), patch.dict(os.environ, env, clear=True), \
            patch.object(sys, "argv", [str(BROKER), *args, "--rules", RULE]), \
            patch.object(subprocess, "run", side_effect=child), contextlib.redirect_stdout(sink):
        try:
            runpy.run_path(str(BROKER), run_name="__main__")
        except SystemExit as stop:
            return stop.code, sink.getvalue().encode()
    raise AssertionError("missing broker exit")


def access_guards(t, base):
    # An otherwise valid policy supplied by the application is not an
    # operator grant. Also refuse duplicate selectors and non-check v2.
    app = base / "untrusted"
    app.mkdir()
    launches = []

    def unexpected(*args, **kwargs):
        launches.append(True)
        raise AssertionError("rejected arguments must not start Cargo")

    for v in VERSIONS:
        grant = dict(GRANT)
        if v == 3:
            grant["boundaries"] = []
        inside, outside = app / "public.json", base / "public.json"
        for file in (inside, outside):
            file.write_bytes(encode(grant))
        denied = [(inside, ["check"]), (outside, ["check", "--rules", RULE])]
        if v == 2:
            denied.append((outside, ["query", RUN]))
        for file, args in denied:
            env = dict(t.env, CORE_AGENT_SCHEMA=f"core.agent.v{v}", CORE_PUBLIC_POLICY=str(file))
            code, data = broker(app, env, args, unexpected)
            assert not launches and code == 3
            assert json.loads(data) == dict(schema=f"core.public.v{v}", status="ERROR",
                                            code="PUBLIC_VIEW_UNAVAILABLE")
    print("broker: 7 preflight refusals, no child process", flush=True)


def route(t, version, *args, rc=0, denied=False):
    # Observe the actual child of the unmodified broker. Compare its unfiltered
    # evidence locally, and compare the serialized broker output across edits.
    grant = dict(GRANT)
    if version == 3:
        grant["boundaries"] = []
    policy = t.work.parents[1] / "public.json"
    policy.write_bytes(encode(grant))
    schema = f"core.agent.v{version}"
    env = dict(t.env, CORE_AGENT_SCHEMA=schema, CORE_PUBLIC_POLICY=str(policy))
    real = subprocess.run
    children = []

    def child(argv, **kw):
        assert argv[:3] == ["cargo", "core", args[0]]
        assert argv.count("--rules") == 1 and argv[argv.index("--rules") + 1] == RULE
        assert argv.count("--public-scope") == 1
        if version == 1:
            assert "--schema" not in argv
        else:
            assert argv[argv.index("--schema") + 1] == schema
        reply = real(argv, **kw)
        children.append(reply)
        return reply

    code, data = broker(t.work, env, args, child)
    reply, = children
    raw = json.loads(reply.stdout)
    view = json.loads(data)
    assert not set(STALE_GRANTS).intersection(raw["public_symbols"])
    if denied:
        assert code == 3 and reply.returncode == 0 and raw["result"]["id"] == args[1]
        assert view == dict(schema=f"core.public.v{version}", status="ERROR", code="PUBLIC_VIEW_UNAVAILABLE")
        return
    assert code == reply.returncode == rc, (version, args[0], code, reply.returncode, raw["status"])
    assert raw["schema"] == schema and view["schema"] == f"core.public.v{version}"
    assert raw["rules"] == view["rules"] == RULE
    assert raw["command"] == view["command"] == args[0] and raw["status"] == view["status"]
    if version == 3:
        assert raw["strict_exit_code"] == raw["effective_exit_code"] == rc and not raw["waived"]
        assert view["workspace_status"] == raw["workspace_status"]
    assert not any(token in data for token in (
        b"private_", b"public_symbols", b"snapshot", b"Cargo.toml", b"src/", b"warning", b"cache",
        b"footprint", b'"ce_', b"attempts", b'"sequence"', b"counterexample",
        b"clause_hits", b"elapsed", str(t.work).encode()))
    return raw, view, data


def refused(raw, schema, args=("check",), rc=0):
    receipt = runpy.run_path(str(BROKER))["receipt"]
    reply = subprocess.CompletedProcess([], rc, encode(raw))
    try:
        receipt(reply, list(args), schema, RULE)
    except (KeyError, ValueError):
        return
    raise AssertionError("mismatched receipt crossed broker boundary")


def receipt_guards(raw):
    for changes in ({"rules": "v1.0"}, {"rules": None}, {"schema": "core.agent.v0"}):
        wrong = dict(raw, **changes)
        if wrong["rules"] is None:
            del wrong["rules"]
        refused(wrong, raw["schema"])


def lookups(t):
    # Change private bodies, names, callers, warning count and proven root
    # count. Only the same two roots remain public despite stale permissions.
    reference = {}
    earlier = {}
    for variant, count in enumerate((2, 4)):
        hidden = f"private_{variant}"
        expr = "x.cos()" if variant else "x.sqrt()"
        support = (SAFE + f"pub fn run(x:f64)->f64 {{ {hidden}(x) }}\n"
                   + f"fn {hidden}(x:f64)->f64 {{ {expr} }}\n"
                   + "pub fn outer(x:f64)->f64 { run(x) }\n")
        extra = "".join(SAFE + f"fn private_{variant}_{i}(x:f64)->f64 {{ run(x) }}\n"
                        for i in range(count - 1))
        extra += ("mod private_module {\n" + SAFE
                  + "pub fn inside(x:f64)->f64 { crate::run(x) }\n}\n")
        t.src.write_bytes((t.original + support + extra).encode())
        pins = {}
        current = {}
        for v in VERSIONS:
            check, view, current[v, "check"] = route(t, v, "check")
            assert check["status"] == "PASS" and not view["diagnostics"]
            assert {SPEND, RUN, CALLER} <= set(check["public_symbols"])
            receipt_guards(check)
            pin = pins[v] = check["snapshot"]
            assert pin != earlier.get(v)
            if v == 3:
                assert check["coverage"]["V"] == check["coverage"]["R"] == 2 + count
                assert set(view["roots"]) == {SPEND, RUN} and view["R"] == view["V"] == 2
            else:
                assert check["coverage"]["roots"] == 2 + count
            if v == 2:
                continue
            for cmd in ("query", "impact"):
                raw, visible, current[v, cmd] = route(t, v, cmd, RUN, "--snapshot", pin)
                assert raw["snapshot"] == pin and raw["status"] == ("FOUND" if v == 3 else "PASS")
                result, item = raw["result"], visible["result"]
                assert result["id"] == item["id"] == RUN
                if cmd == "query":
                    assert result["evidence"] == "verified" and result["calls"] == ["meter::" + hidden]
                    if v == 3:
                        assert result == check["roots"][RUN] and item["evidence"] == "verified"
                    else:
                        assert item["verified"] and item["calls"] == []
                else:
                    expected = {CALLER, "meter::private_module::inside",
                                *(f"meter::{hidden}_{i}" for i in range(count - 1))}
                    assert set(result["direct"]) == expected
                    if v == 3:
                        assert result["roots"][RUN] == check["roots"][RUN]
                        assert item["dependent_roots"] == [RUN]
                    else:
                        assert item["direct"] == [CALLER]
                if not variant:
                    # The local index is allowed to answer a formerly public
                    # target. The broker must withhold the entire reply.
                    target = "meter::private_module::inside" if cmd == "query" else "meter::private_0_0"
                    route(t, v, cmd, target, "--snapshot", pin, denied=True)
                if variant:
                    stale, stripped, _ = route(t, v, cmd, RUN, "--snapshot", earlier[v], rc=2)
                    assert stale["status"] == "STALE" and "result" not in stale and "result" not in stripped
        assert pins[1] == pins[2] != pins[3]
        earlier = pins
        # Multiple denied roots share the same public failure. No private
        # count or change of private helper name may leak through diagnostics.
        t.src.write_bytes((t.original + support.replace(expr, "if x != x { panic!() } x") + extra).encode())
        for v in VERSIONS:
            bad, public, current[v, "reject"] = route(t, v, "check", rc=1)
            assert bad["status"] == "REJECT"
            failures = [d["symbol"] for d in bad["diagnostics"] if d["code"] == "PANIC"]
            assert len(failures) == 1 + count
            assert {RUN, f"meter::{hidden}_0", "meter::private_module::inside"} <= set(failures)
            assert RUN in bad["public_symbols"]
            issue, = public["diagnostics"]
            assert issue["code"] == "PANIC" and issue["symbol"] == RUN
        if variant:
            assert current == reference, "public bytes changed under private implementation replacement"
        reference = current
    print("wire: 3 schemas, 10 byte-identical projections despite stale grants, 9 refusals per variant, 4 private lookups denied, 4 STALE", flush=True)


def behavior(t):
    # A denied L1 must not start the adapter. A genuine L2 counterexample
    # remains replayable locally by its exact number but never leaves the broker.
    _, faulty, _, semantic = t.faults()
    for v in (1, 3):
        t.src.write_bytes(faulty.encode())
        bad, view, _ = route(t, v, "verify", SPEND, "--seed", "7", rc=1)
        assert bad["l1"]["status"] == "REJECT" and bad["l2"]["status"] == "NOT_RUN"
        assert view["l2"]["status"] == "NOT_RUN"
        assert "attempts" not in bad["l2"]
        t.src.write_bytes(semantic.encode())
        fail, visible, _ = route(t, v, "verify", SPEND, "--seed", "7", rc=1)
        assert fail["status"] == "COUNTEREXAMPLE" and fail["l1"]["status"] == "PASS"
        assert visible["l2"]["status"] == "COUNTEREXAMPLE"
        if v == 3:
            assert fail["roots"][SPEND]["evidence"] == "verified"
        case = fail["l2"]["ce_id"]
        selection = ["--rules", RULE] + (["--schema", "core.agent.v3"] if v == 3 else [])
        assert fail["l2"]["command"].split() == ["cargo", "core", "replay", case, *selection, "--json"]
        # A replay command must pin its rules even when they match the current default.
        wrong = dict(fail, l2=dict(fail["l2"], command=f"cargo core replay {case} --json"))
        refused(wrong, fail["schema"], ("verify", SPEND, "--seed", "7"), 1)
        other = 3 if v == 1 else 1
        mismatch, blocked, _ = route(t, other, "replay", case, rc=2)
        assert mismatch["l1"]["status"] == "PASS" and blocked["l2"]["status"] == "UNKNOWN"
        assert mismatch["l2"]["reason"] == "REPLAY_BINDING_CHANGED" and "attempts" not in mismatch["l2"]
        replay, projected, _ = route(t, v, "replay", case, rc=1)
        assert replay["snapshot"] == fail["snapshot"] == replay["l2"]["origin_snapshot"]
        assert replay["l2"]["ce_id"] == case and replay["l2"]["attempts"] == 1
        assert replay["l2"]["reproduced"] and replay["l2"]["scope"] == "saved_sequence_only"
        assert projected["l2"]["status"] == "COUNTEREXAMPLE"
        t.src.write_bytes(t.original.encode())
        repaired, _, _ = route(t, v, "replay", case)
        assert repaired["l2"]["ce_id"] == case and repaired["status"] == "BOUNDED_PASS"
    print("L2: denied L1 not run, old hints and cross-schema replay refused, exact replay and repair under v1/v3", flush=True)


def previews(t):
    # The adapter is the ordinary public meter example. The replacement
    # rechecks the complete edited workspace, including a v0.8-only root.
    manifest = t.work / "Cargo.toml"
    manifest.write_bytes(manifest.read_bytes() + b"\n" + relation(GOOD, source="meter::legacy").encode())
    prefix = t.original.split("    if amount")[0]
    head = "(meter:&mut Meter, amount:u8)->Result<(),u8>"
    src = (prefix + "    legacy(meter,amount)\n}\n"
           + "fn legacy" + head + "{let _=Box::new(amount);Ok(())}\n"
           + SAFE + "pub fn good" + head
           + "{meter.remaining=meter.remaining.checked_sub(amount).ok_or(1u8)?;Ok(())}\n"
           + SAFE + "fn private_float(x:f32)->f32{x.sqrt()}\n")
    t.src.write_bytes(src.encode())
    before = files(t.work)
    expected = replace(GOOD, "crate::good", ("meter", "amount"), state="BOUNDED_PASS")
    for v in (2, 3):
        args = ("check", "--schema", f"core.agent.v{v}", "--stats", "--preview-stats")
        off = t.core(*args, "--no-suggestions", rc=1)
        assert off["rules"] == RULE and off["preview_cache"] == []
        assert not off["cache"]["advice"]["attempts"]
        actual = t.core(*args, rc=1)
        assert actual["rules"] == RULE and actual["snapshot"] == off["snapshot"]
        assert actual["coverage"] == off["coverage"] and actual["status"] == off["status"] == "REJECT"
        if v == 3:
            assert actual["roots"] == off["roots"]
            assert actual["roots"][SPEND]["evidence"] == "violation"
            assert actual["roots"]["meter::private_float"]["evidence"] == "verified"
        advice = actual["cache"]["advice"]
        assert advice["attempts"] == advice["cargo_checks"] == advice["adapter_builds"] == 1
        assert len(actual["preview_cache"]) == 1 and not advice["counterexamples"]
        issue, = [d for d in actual["diagnostics"] if d["severity"] != "warning"]
        assert issue["code"] == "ALLOC" and issue["operations_status"] == "complete"
        op, = issue["available_operations"]
        assert {k: op[k] for k in expected} == expected
        raw, view, _ = route(t, v, "check", rc=1)
        assert raw["snapshot"] == actual["snapshot"]
        diag, = view["diagnostics"]
        assert diag["symbol"] == SPEND and diag["code"] == "ALLOC"
        public, = diag["available_operations"]
        assert {k: public[k] for k in expected} == expected
        if v == 3:
            proof = op["verification"]
            assert proof["seed"] == 7 and proof["attempts"] == 340 and proof["domain"]["protocol"] == 1
            assert public["verification"] == dict(mode="reference", scope="generated_sequences",
                                                  protocol=1, reference_checked=True)
        assert files(t.work) == before and not list(t.work.parent.glob(".core-preview-*"))
    print("preview: v2/v3 rechecked the proposed edit, bounded behavior, original still REJECT", flush=True)


def main(parent):
    assert __debug__ and shutil.which("cargo-core")
    trial = Trial(parent, "starter", RULE)
    # Mirror the SDK-only frozen inputs used by check_rules.py. Keep the
    # policy home, preview pool, counterexamples and builds inside the lab.
    snapshot(parent, ROOT / "examples/invoice-import")
    cargo = parent / "cargo-home"
    owner = parent / "owner"
    owner.mkdir(mode=0o700)
    cargo.mkdir()
    (cargo / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "sdk"\n[source.sdk]\ndirectory = '
        + json.dumps((parent / "sources").as_posix()) + "\n", encoding="utf-8")
    trial.env.update(CARGO_HOME=str(cargo), HOME=str(owner), USERPROFILE=str(owner),
                     RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")))
    onboarding(trial, parent)
    access_guards(trial, parent)
    lookups(trial)
    behavior(trial)
    previews(trial)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="protocol-") as root:
        main(Path(root).resolve())
