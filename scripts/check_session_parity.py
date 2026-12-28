"""G0/G1. Real stdio reports vs isolated, full cold CLI checks on public inputs."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

from check_enqueue import CHAIN, F
from session_client import Client, RpcError
from v04.mixed.lab import Lab, ROOT, encode, sha

COST = ROOT / "docs/v0.6/cost"
INPUTS = runpy.run_path(str(COST / "check.py"))["inputs"]
CASES = json.loads((COST / "frozen.json").read_bytes())["cases"]
LOOKUPS = ("query", "impact")


def same(a, b, label):
    """Compare every key including unknown/new fields, without dumping the document."""
    if encode(a) != encode(b):
        changed = sorted(k for k in a.keys() | b.keys()
                         if k not in a or k not in b or encode(a[k]) != encode(b[k]))
        raise AssertionError((label, "different fields", changed))


def denied(code, method, *args, **kwargs):
    try:
        method(*args, **kwargs)
    except RpcError as error:
        assert error.code == code, (method.__name__, code, error.code)
        return
    raise AssertionError((method.__name__, "expected error", code))


def stale(client, scope, snapshot, symbol):
    # Bypass local filtering to prove that the server itself rejects stale evidence.
    for method in LOOKUPS:
        denied(-32001, client.call, method, dict(scope=scope, snapshot=snapshot, symbol=symbol))


def cold(lab, app, rule, expected, *args, binary=None):
    flags = ["--rules", rule] if rule else []
    p = subprocess.run([binary or lab.cli, *args, "--json", "--cold", *flags],
                       env=lab.env, cwd=app, capture_output=True, timeout=180)
    assert p.returncode == expected, (app.name, args[0], rule, p.returncode, expected)
    doc = json.loads(p.stdout)
    assert doc["schema"] == "core.agent.v1" and doc["command"] == args[0]
    return doc


def compare_check(client, ws, lab, app, rule, rc, release):
    actual = client.check(ws)
    assert client.last_exit_code == rc
    expected = cold(lab, app, rule, rc, "check")
    same(actual, expected, (app.name, rule, rc))
    assert actual["status"] == ("PASS", "REJECT", "UNKNOWN")[rc]
    assert actual["coverage"]["roots"] == 1
    assert actual["snapshot"].startswith("s_")
    baseline = None
    if release:
        baseline = cold(lab, app, rule, rc, "check", binary=release)
        # Snapshot identity explicitly includes the executable digest.
        assert baseline["snapshot"].startswith("s_")
        assert baseline["snapshot"] != expected["snapshot"]
        same(baseline, dict(expected, snapshot=baseline["snapshot"]), "v0.6.0")
    return actual, baseline


def compare_lookups(client, ws, lab, app, symbol, snapshot, release, baseline):
    for method in LOOKUPS:
        actual = client.lookup(ws, method, symbol)
        assert client.last_exit_code == 0
        expected = cold(lab, app, "v0.6", 0, method, symbol, "--snapshot", snapshot)
        if release:
            reference = cold(lab, app, "v0.6", 0, method, symbol, "--snapshot", baseline["snapshot"],
                             binary=release)
            same(reference, dict(expected, snapshot=baseline["snapshot"]), ("v0.6.0", method))
        assert actual["result"]["id"] == symbol
        if method == "query":
            assert actual["result"]["evidence"] == "verified"
        else:
            # last_change describes the previous persistent write, absent on a cold read.
            assert expected["result"]["last_change"] is None
            recent = actual["result"]["last_change"]
            if recent is not None:
                assert recent["published"] is True and symbol in recent["executed"]
                expected["result"]["last_change"] = recent
        same(actual, expected, (app.name, method))


def previous_sdk(data):
    # Only the comparison against the published CLI needs a shared older SDK.
    assert b'0.8.0"' in data
    return data.replace(b'0.8.0"', b'0.6.0"')


def fixture(lab, name, release=None):
    # Reuse the canonical public source and edit recipe with the checkout's SDK.
    files = INPUTS("starter" if name == "enqueue" else name)
    if name == "enqueue":
        files["src/lib.rs"] = (F / "enqueue/input.rs").read_bytes()
        changed = (F / "unguarded/input.rs").read_bytes()
        symbol = "meter::enqueue"
    else:
        case = CASES[name]
        symbol = case["root"]
        old, new = (part.encode() for part in case["edit"])
        original = files["src/lib.rs"]
        assert sha(original) == case["files"]["src/lib.rs"] and original.count(old) == 1
        changed = original.replace(old, new)
        assert sha(changed) == case["edited_sha256"]
    app = lab.work / "repo/examples" / name
    for rel, content in files.items():
        path = app / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if release and rel in ("Cargo.toml", "Cargo.lock"):
            content = previous_sdk(content)
        path.write_bytes(content)
    return app, symbol, files["src/lib.rs"], changed


def cycle(client, lab, name, release):
    app, symbol, original, changed = fixture(lab, name, release)
    src = app / "src/lib.rs"
    ws = client.open(app, rules="v0.6")
    versions = []
    steps = [(original, 0), (changed, int(name == "enqueue")), (original, 0)]
    if name == "enqueue":
        steps.extend([((F / "dynamic-helper/input.rs").read_bytes(), 2), (original, 0)])
    for index, (body, rc) in enumerate(steps):
        if index:
            src.write_bytes(body)
            if index == 1:
                # A filesystem edit without a notification must fail closed, too.
                stale(client, ws.scope, versions[-1], symbol)
            client.invalidate(ws)
            stale(client, ws.scope, versions[-1], symbol)
        else:
            first_scope = dict(ws.scope)
        doc, baseline = compare_check(client, ws, lab, app, "v0.6", rc, release)
        current = doc["snapshot"]
        if index:
            assert current != versions[-1]
            assert (current == versions[0]) == (body == original)
        versions.append(current)
        if index == 2:
            # Identical restored snapshot, but a revoked generation.
            stale(client, first_scope, current, symbol)
        if rc:
            issue, = [d for d in doc["diagnostics"] if d["severity"] != "warning"]
            assert issue["symbol"] == symbol
            if rc == 1:
                assert issue["code"] == "ALLOC" and issue["path"] == CHAIN
            else:
                assert issue["code"] == "UNKNOWN" and issue["reason"] == "UNSUPPORTED_SIGNATURE"
                assert issue["path"] == [symbol, "meter::emit"]
            stale(client, ws.scope, current, symbol)
        else:
            compare_lookups(client, ws, lab, app, symbol, current, release, baseline)
        print("parity", name, index, doc["status"], "cold fields and exit OK", flush=True)
    client.close(ws)
    return app


def versions(client, lab, app, release):
    # Match the direct-binding control in check_rules.py. v0.1 predates entry().
    src = app / "src/lib.rs"
    original = src.read_bytes()
    entry = b"#[core_contracts::entry(use_units)]\n"
    assert original.count(entry) == 1
    src.write_bytes(original.replace(entry, b""))
    try:
        denied(-32602, client.open, app, rules="v0.7")
        bad = cold(lab, app, "v0.7", 3, "check")
        assert bad["status"] == "ERROR" and bad["diagnostics"][0]["reason"] == "BAD_RULES"
        snapshots = set()
        for number in range(1, 7):
            rule = f"v0.{number}"
            ws = client.open(app, rules=rule)
            view, _ = compare_check(client, ws, lab, app, rule, 0, release)
            snapshots.add(view["snapshot"])
            client.close(ws)
        assert len(snapshots) == 6 and view["rules"] == "v0.6"
        ws = client.open(app, rules="v0.8")
        view, _ = compare_check(client, ws, lab, app, "v0.8", 0, None)
        assert view["rules"] == "v0.8" and view["snapshot"] not in snapshots
        client.close(ws)
        ws = client.open(app)
        default, _ = compare_check(client, ws, lab, app, None, 0, None)
        same(default, view, "implicit rules")
        client.close(ws)
    finally:
        src.write_bytes(original)
    print("seven explicit rules, default v0.8 and invalid v0.7 OK", flush=True)


def main(tmp):
    lab = Lab(tmp / "lab", Path(shutil.which("cargo-core")))
    assert "CARGO_TARGET_DIR" not in lab.env
    release = os.environ.get("CORE_SESSION_RELEASE")
    if release:
        release = Path(release).resolve(strict=True)
        digest = sha(release.read_bytes())
        assert digest != sha(lab.cli.read_bytes())
        version = subprocess.check_output([release, "--version"], env=lab.env, cwd=tmp, timeout=20)
        assert version.startswith(b"cargo-core 0.6.0 (rules v0.6 default")
        print("v0.6.0 control", digest, flush=True)
        for crate in ("core-contracts", "core-spec"):
            manifest = lab.work / "repo/crates" / crate / "Cargo.toml"
            manifest.write_bytes(previous_sdk(manifest.read_bytes()))
    with Client(tmp, lab.env) as client:
        starter = cycle(client, lab, "starter", release)
        cycle(client, lab, "concrete", release)
        cycle(client, lab, "enqueue", release)
        versions(client, lab, starter, release)
    print("session parity counters", json.dumps(client.counters, sort_keys=True), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp).resolve())
