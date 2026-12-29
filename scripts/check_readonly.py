"""G5. Real public publications first, then in-memory reads with fail-closed I/O traps."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from check_diff import Lab, assert_unchanged, files
from check_lsp import HOVER, NAV, document, editor, nav, replace, sample, span
from e2e import ROOT, stage

sys.path.insert(0, str(ROOT / "skills/core-rust/scripts"))
import agent
import readonly

RULE = "v0.8"
NAME = "meter::enqueue"
NAMES = [NAME, "meter::direct", "meter::outer", "meter::emit", "meter::hidden"]
ACTIVE = False
IO = []
COUNTS = {"reads": 0, "states": [], "receipts": 0}


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def audit(event, args):
    if ACTIVE and (event.startswith(("subprocess.", "socket.", "os.", "http.", "urllib.", "shutil."))
                   or event in {"open", "ctypes.dlopen", "ctypes.dlsym", "winreg.OpenKey"}):
        IO.append(event)
        raise AssertionError("I/O during read")


@contextmanager
def no_io():
    global ACTIVE
    ACTIVE = True
    try:
        yield
    finally:
        ACTIVE = False


POLICY = encode(dict(symbols=NAMES, paths=[], bindings=[], terminals=[], boundaries=[], numeric_actions=False))


def stamp(method, state, wire):
    return dict(policy_epoch=1, policy_sha256=digest(POLICY), receipt_sha256=digest(wire),
                trusted=True, connected=True, rules=RULE, method=method,
                symbol=None if method == "diff" else NAME, state=state)


def request(pub, wire, code, status, *, live=None, **opts):
    params = dict(method=pub["method"], symbol=pub["symbol"], published=pub,
                  current=live or (lambda: pub), wire=wire, policy=POLICY, returncode=code, rules=RULE)
    COUNTS["reads"] += 1
    with no_io():
        view = readonly.read(**(params | opts))
    assert view["status"] == status, (pub["method"], view["status"], status)
    if status in ("DENIED", "DRAFT", "STALE"):
        assert set(view) == {"schema", "status", "rules"}
    else:
        assert view["freshness"] == "CURRENT" and view["rules"] == RULE
        assert view["scope"] == "permitted_subset"
    assert not any(s in encode(view) for s in (b"src/", b"snapshot", b"uri", b"epoch", b"policy",
                                                b"::hidden", b"::emit", b"core.agent", b"pid"))
    return view


def prepare(cli, app, env, event, method, expected):
    # Explicit test setup outside the assistant. These CLI commands run Cargo.
    child = subprocess.run([cli, method, NAME, "--public-scope", "--snapshot", event["snapshot"],
                            "--json", "--cold", "--rules", RULE],
                           env=env, cwd=app, capture_output=True, timeout=180)
    assert child.returncode == expected, (method, child.returncode)
    raw = agent.decode(child.stdout)
    assert raw["snapshot"] == event["snapshot"] and raw["status"] == event["status"]
    assert NAME in raw["public_symbols"] and "meter::hidden" not in raw["public_symbols"]
    COUNTS["receipts"] += 1
    return child.stdout


def public_case(name):
    text = sample(name).replace("struct Buffer", "pub struct Buffer")
    for symbol in ("enqueue", "direct", "outer"):
        text = text.replace("fn " + symbol + "(", "pub fn " + symbol + "(")
    return text + "\r\nfn hidden(dst: &mut Buffer) { enqueue(dst, 2); }\r\n"


def compare(root, cli):
    app = stage(root / "lsp", "starter").resolve()
    src = app / "src/lib.rs"
    env = dict(os.environ, CARGO_NET_OFFLINE="true", RUSTUP_TOOLCHAIN="stable")
    for key in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER", "RUSTC_WRAPPER",
                "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_TARGET", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)
    for tool in ("rustc", "cargo"):
        path = subprocess.check_output(["rustup", "which", "--toolchain", "stable", tool],
                                       env=env, cwd=root, text=True, timeout=30)
        env[tool.upper()] = str(Path(path.strip()).resolve(strict=True))
    # Verify the installed pair but do not inject a compiler override.
    compiler = Path(env.pop("RUSTC"))
    assert compiler.parent == Path(env["CARGO"]).parent
    env["PATH"] = str(compiler.parent) + os.pathsep + env["PATH"]
    good, bad, dynamic = map(public_case, ("enqueue", "unguarded", "dynamic-helper"))
    src.write_bytes(good.encode())
    with editor(root, env, app) as c:
        c.authorize(app, True, rules=RULE)
        c.open(src, 1)
        c.save(src)
        state = c.complete(app, "PASS")
        query = prepare(cli, app, env, state, "query", 0)
        impact = prepare(cli, app, env, state, "impact", 0)
        key = stamp("query", state, query)
        h = c.call(HOVER, dict(textDocument=document(src, 1), position=span(good, "enqueue", c.encoding)["start"]))
        lines = h["contents"]["value"].splitlines()
        flags = json.loads(lines[1].removeprefix("Contract: "))
        raw = c.call("core/impact", nav(src, 1, state))
        assert all(raw[k] == state[k] for k in ("snapshot", "generation", "epoch"))
        before = files(app)
        first = request(key, query, 0, "FOUND")
        assert lines[0] == first["symbol"] == raw["symbol"] == NAME
        assert lines[2] == "Evidence: " + first["evidence"] + " verified (" + first["rules"] + ")"
        assert first["calls"] == []
        for field in ("no_alloc", "no_panic"):
            assert first[field] is flags[field] is True
        reach = request(stamp("impact", state, impact), impact, 0, "FOUND")
        # The stale grant includes a private caller which must never survive.
        assert "meter::hidden" in [row["symbol"] for row in raw["direct"]]
        for field, label in (("direct", "meter::direct"), ("transitive", "meter::outer")):
            assert reach[field] == [label] == [row["symbol"] for row in raw[field] if row["symbol"] == label]
        assert reach["evidence"] == "L1_INDEX" and reach["symbol"] == NAME
        for method in ("check", "verify", "replay", "apply"):
            request(key, query, 0, "DENIED", method=method)
        request(key, query, 0, "STALE", published=None)
        request(key, query, 0, "STALE", live=lambda: None)
        request(key, query, 0, "DENIED", live=lambda: dict(key, trusted=False))
        request(key, query, 0, "DENIED", live=lambda: dict(key, connected=False))
        request(key, query, 0, "DENIED", symbol="meter::hidden")
        stripped = encode(dict(agent.decode(POLICY), symbols=[]))
        revoked = dict(key, policy_sha256=digest(stripped), policy_epoch=3)
        request(revoked, query, 0, "DENIED", policy=stripped)
        for invalid in ("v1.0", "v0.1", "v0.2", "v0.3", "v0.4", "v0.5", "v0.6", "v0.7", "v0.9", "unknown"):
            request(key, query, 0, "DENIED", rules=invalid)
        request(key, query, 0, "DENIED", policy=POLICY + b" ")
        request(key, query + b" ", 0, "DENIED")
        request(key, query, 0, "STALE", live=lambda: dict(key, policy_epoch=2))
        for change in (dict(policy_epoch=2), dict(state=dict(state, generation=state["generation"] + 1)),
                       dict(state=dict(state, epoch="other")), dict(state=dict(state, versions={})),
                       dict(state=dict(state, uri="file:///other")), dict(state=dict(state, snapshot=None))):
            replies = iter((key, dict(key, **change)))
            request(key, query, 0, "STALE", live=lambda: next(replies))
        assert_unchanged(before, files(app), 0)
        c.change(src, 2, bad)
        draft = c.expect(app, "DRAFT")
        request(key, query, 0, "DRAFT", live=lambda: dict(key, state=draft))
        src.write_bytes(bad.encode())
        c.save(src)
        violation = c.complete(app, "REJECT")
        w = c.call(NAV, nav(src, 2, violation))
        assert w["code"] == "ALLOC" and w["complete"]
        reject = prepare(cli, app, env, violation, "query", 1)
        rejected = request(stamp("query", violation, reject), reject, 1, "REJECT")
        assert rejected["evidence"] == "NONE"
        replace(c, src, 3, good)
        restored = c.complete(app, "PASS")
        assert restored["snapshot"] == state["snapshot"] and restored["generation"] > state["generation"]
        request(key, query, 0, "STALE", live=lambda: dict(key, state=restored))
        replace(c, src, 4, dynamic)
        unknown = c.complete(app, "UNKNOWN")
        blind = prepare(cli, app, env, unknown, "query", 2)
        witness = c.call(NAV, nav(src, 4, unknown))
        gap = request(stamp("query", unknown, blind), blind, 2, "UNKNOWN")
        assert witness["code"] == gap["status"] and not witness["complete"]
        assert gap["reason"] == "WORKSPACE_INCOMPLETE" and gap["evidence"] == "NONE"
        COUNTS.update(states=["current", "draft", "stale", "unknown", "denied", "policy_changed"],
                      editor_checks=4, impact_tiers=2)
    return good, bad


def committed(root, cli, sources):
    # Create two public revisions once. The reader receives only agent.diff_projection.
    lab = Lab(root / "git", cli)
    repo = lab.work / "repo"
    app = repo / "examples/starter"
    shutil.copytree(ROOT / "examples/starter", app, ignore=shutil.ignore_patterns("target"))
    src = app / "src/lib.rs"
    env = dict(lab.env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
                                        "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                                        "-c", "user.email=fixture@example.invalid", *args],
                                       cwd=repo, env=env, text=True).strip()

    git("init", "-q")
    ids = []
    for i, source in enumerate(sources):
        src.write_bytes(source.encode())
        git("add", "-A")
        git("commit", "-qm", "public case " + str(i))
        ids.append(git("rev-parse", "HEAD"))
    src.write_bytes(b"// Unsaved comparison control\n")
    before = files(repo)
    p = subprocess.run([cli, "diff", "--base", ids[0], "--head", ids[1], "--json", "--rules", RULE],
                       cwd=app, env=env, capture_output=True, timeout=180)
    assert p.returncode == 1, p.returncode
    obj = agent.diff_projection(agent.decode(p.stdout), ids, dict(symbols=set(NAMES)), 1, RULE)
    assert obj["changes"] and not obj["includes_uncommitted"] and not obj["l2_executed"]
    wire = encode(obj)
    pin = stamp("diff", dict(base=ids[0], head=ids[1]), wire)
    view = request(pin, wire, 1, "REGRESSION")
    assert view["source"] == "committed" and not view["includes_uncommitted"]
    assert view["changes"] == obj["changes"] and view["exit_code"] == 1
    request(pin, wire, 1, "STALE", live=lambda: dict(pin, state=dict(base=ids[1], head=ids[0])))
    request(stamp("diff", pin["state"], p.stdout), p.stdout, 1, "DENIED")
    assert_unchanged(before, files(repo), p.returncode)
    COUNTS.update(committed_pairs=1)


def main():
    assert __debug__ and os.environ["CARGO_NET_OFFLINE"] == "true"
    sys.addaudithook(audit)
    cli = Path(shutil.which("cargo-core")).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="g5-read-") as temp:
        root = Path(temp).resolve()
        committed(root, cli, compare(root, cli))
    assert not IO
    COUNTS.update(blocked_io_events=len(IO))
    print("G5 readonly", json.dumps(COUNTS, sort_keys=True), flush=True)
    if out := os.environ.get("CORE_G5_OUT"):
        with (Path(out) / "readonly.json").open("x") as dest:
            json.dump(COUNTS, dest, sort_keys=True, indent=2)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        print("G5 readonly failed", type(exc).__name__,
              [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-5:]], flush=True)
        raise SystemExit(1) from None
