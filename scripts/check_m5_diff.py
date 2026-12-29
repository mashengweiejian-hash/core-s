"""Offline v0.8 Git controls on disposable public Cargo projects.

With a debug cargo-core on PATH, run python3 -Bu scripts/check_m5_diff.py.
--demo selects the four new controls. --historical also checks two actual
starter releases in a full checkout. No L2 process is requested.
"""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

from check_diff import BROKER, Lab, QUOTE, ROOT, assert_unchanged, encode, files, sha, tree
from check_enqueue import CHAIN, F

RULES = "v0.8"
PROJECT = runpy.run_path(str(BROKER))["diff_projection"]
CONTRACT = "#[core_contracts::contract(no_alloc, no_panic)]"
BOX = "::std::boxed::Box::new"
SPEND = "meter::spend"
STATE = ("NO_REGRESSION", "REGRESSION", "INCOMPARABLE", "ERROR")


def issue(root, path, reason="EXPLICIT_HEAP_REQUEST", code="ALLOC"):
    return dict(symbol=root, code=code, reason=reason, path=path)


def diagnostics(items, expected):
    keys = ("symbol", "code", "reason", "path")
    actual = [{k: item[k] for k in keys} for item in items if item.get("severity") != "warning"]
    assert sorted(actual, key=encode) == sorted(expected, key=encode), (actual, expected)


def witnesses(row, base, head):
    # Check the union, including the null half of every one-sided witness.
    symbols = set(base) | set(head)
    assert len(row["impact"]) == len(symbols), row["impact"]
    for side, routes in (("base", base), ("head", head)):
        got = {caller["symbol"]: caller[side] for caller in row["impact"]}
        assert got == {s: routes.get(s) for s in symbols}, (side, got, routes)


def routes(root):
    module, name = root.rsplit("::", 1)
    direct = f"{module}::direct_{name}"
    outer = f"{module}::outer_{name}"
    return {direct: [direct, root], outer: [outer, direct, root]}


def callers(name, params, args):
    return (f"fn direct_{name}({params}) {{ {name}({args}); }}\n"
            f"fn outer_{name}({params}) {{ direct_{name}({args}); }}\n")


def pair(doc, old, new, loss=(), gain=(), review=(), match="exact"):
    row, = [r for r in doc["records"]
            if tuple((r[k] or {}).get("symbol") for k in ("before", "after")) == (old, new)]
    assert row["match"] == match, (old, new, row["match"])
    for key, want in (("regressions", loss), ("additions", gain), ("review", review)):
        assert row[key] == list(want), (old, new, key, row[key], want)
    return row


def view(doc, ids, allow):
    rc = doc["exit_code"]
    shown = PROJECT(doc, ids, {"symbols": set(allow)}, rc, RULES)
    # Compare the entire public record. No extra metadata, hashes or hidden counts.
    expected = set()
    for r in doc["records"]:
        a = r["before"] or r["after"]
        if a["public"] and a["symbol"] in allow:
            for key in ("regressions", "additions", "review"):
                expected.update((a["symbol"], key, reason) for reason in r[key])
    assert shown == dict(schema="core.diff.v1", view="public", command="diff", rules=RULES,
                         exit_code=rc, status=STATE[rc], includes_uncommitted=False, l2_executed=False,
                         changes=[dict(symbol=s, layer=k, reason=r) for s, k, r in sorted(expected)])
    return encode(shown)


class Suite:
    def __init__(self, temp, cli):
        self.lab = Lab(temp / "fixture", cli)
        self.repo = self.lab.work / "repo"
        self.app = self.repo / "examples/starter"
        shutil.copytree(ROOT / "examples/starter", self.app, ignore=shutil.ignore_patterns("target"))
        self.src = self.app / "src/lib.rs"
        self.toml = self.app / "Cargo.toml"
        self.env = dict(self.lab.env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
        self.git("init", "-q")
        self.git("add", "-A")

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
             "-c", "gc.auto=0", "-c", "maintenance.auto=false",
             "-c", "user.email=fixture@example.invalid", *args],
            cwd=cwd or self.repo, env=self.env, text=True).strip()

    def commit(self, label, body=None):
        if body is not None:
            self.src.write_bytes(body.encode())
        # Only previously staged paths. Never add the build or untracked controls.
        self.git("commit", "-qam", label)
        return self.git("rev-parse", "HEAD")

    def invoke(self, args, rc, *, cwd=None, tree_root=None, cli=None):
        before = files(tree_root or self.repo)
        p = subprocess.run([*(cli or [self.lab.cli]), *args], cwd=cwd or self.app,
                           env=self.env, capture_output=True, timeout=90)
        assert_unchanged(before, files(tree_root or self.repo), p.returncode)
        assert p.returncode == rc, (rc, p.returncode, p.stdout[-800:], p.stderr[-220:])
        return p.stdout

    def diff(self, base, head, rc, *, cwd=None, tree_root=None, manifest=None):
        args = ["diff", "--base", base, "--head", head, "--rules", RULES, "--json"]
        if manifest:
            args += ["--manifest-path", manifest]
        doc = json.loads(self.invoke(args, rc, cwd=cwd, tree_root=tree_root))
        assert doc["exit_code"] == rc
        ids = [base, head]
        view(doc, ids, set())
        visible = set()
        for row in doc["records"]:
            for key in ("before", "after"):
                side = row[key]
                if side is not None:
                    assert side["behavior"]["executed"] is False
                    visible.add(side["symbol"])
        view(doc, ids, visible)
        if doc["records"]:
            assert doc["base"]["tools"] == doc["head"]["tools"]
            assert doc["base"]["tools"]["rules"] == RULES
            assert doc["base"]["config"] == doc["head"]["config"]
            for key, label in (("before", "base"), ("after", "head")):
                cov = doc[label]["coverage"]
                assert cov["complete"] and cov["R"] == sum(
                    r[key] is not None and r[key]["declared"] is not None for r in doc["records"])
        print("diff", base[:8], head[:8], rc, doc["status"], doc["incomplete"], flush=True)
        return doc


# Four disjoint inputs in one crate. Each change touches only the intended
# implementation, field type, guard or terminal operation. No root calls another.
IMPLEMENTATION = """pub struct Device { value: u8 }
trait Writer { fn write(&mut self, n: u8); }
impl Writer for Device {
    fn write(&mut self, n: u8) { self.value = n; }
}
fn dispatch<T: Writer>(d: &mut T, n: u8) { d.write(n); }

#[core_contracts::contract(no_alloc, no_panic)]
pub fn update(d: &mut Device, n: u8) { dispatch(d, n); }
"""
FIELD = """struct Plain {}
impl Drop for Plain { fn drop(&mut self) {} }
struct Reserve {}
impl Drop for Reserve { fn drop(&mut self) { let _alloc = Box::new(1u8); } }
pub struct Bag { slot: Plain }

#[core_contracts::contract(no_alloc, no_panic)]
pub fn release(_bag: Bag) {}
"""
LAZY = """fn allocate(x: u8) -> bool { let _heap = Box::new(x); true }

#[core_contracts::contract(no_alloc, no_panic)]
pub fn scan(xs: &[u8]) { let _ = xs.iter().map(|x| allocate(*x)); }
"""


def reject_tampering(doc, ids):
    for edit in ("before", "after", "rules", "commit", "base", "head", "schema"):
        changed = deepcopy(doc)
        if edit in ("before", "after"):
            changed["records"][0][edit]["behavior"]["executed"] = True
        elif edit == "rules":
            changed["rules"] = "v1.0"
        elif edit == "base":
            changed[edit]["tools"]["rules"] = "v1.0"
        elif edit == "head":
            changed[edit]["tools"]["select"]["rules"] = "v1.0"
        elif edit == "schema":
            changed["head"]["tools"]["select"]["schema"] = "core.agent.v2"
        else:
            changed["head"]["commit"] = ids[0]
        try:
            PROJECT(changed, ids, {"symbols": set()}, 1, RULES)
        except ValueError:
            continue
        raise AssertionError(f"accepted inconsistent diff receipt: {edit}")


def modern(s):
    capacity = (F / "enqueue/input.rs").read_text()
    unguarded = (F / "unguarded/input.rs").read_text()
    assert capacity.replace("""        if self.bytes.len() == self.bytes.capacity() {
            return false;
        }
""", "") == unguarded
    # The private capacity root is deliberately also granted in the allowlist.
    roots = {
        "meter::update": issue("meter::update", [
            "meter::update", "meter::dispatch::<meter::Device>",
            "<meter::Device as meter::Writer>::write", BOX]),
        "meter::release": issue("meter::release", [
            "meter::release", "meter::Reserve::<Drop>", BOX,
            "field meter::Bag.slot", "drop meter::Reserve"]),
        "meter::enqueue": issue("meter::enqueue", CHAIN, "CAPACITY_GROWTH"),
        "meter::scan": issue("meter::scan", [
            "meter::scan", "meter::allocate", BOX, "xs.len Greater 0", "iter: first"]),
    }
    source = (IMPLEMENTATION + FIELD + capacity + LAZY
              + callers("update", "d: &mut Device, x: u8", "d, x")
              + callers("release", "bag: Bag", "bag")
              + callers("enqueue", "d: &mut Buffer, x: u8", "d, x")
              + callers("scan", "xs: &[u8]", "xs"))
    changes = (("self.value = n;", "let _heap = Box::new(n);"),
               ("slot: Plain", "slot: Reserve"), (capacity, unguarded),
               ("allocate(*x));", "allocate(*x)).any(|v| v);"))
    changed = source
    for old, new in changes:
        assert changed.count(old) == 1
        changed = changed.replace(old, new)
    versions = []
    for name, body, rc in [("baseline", source, 0), ("regression", changed, 1), ("restore", source, 0)]:
        versions.append(s.commit(name, body))
        result = subprocess.run([s.lab.cli, "check", "--rules", RULES, "--json"], cwd=s.app,
                                env=s.env, capture_output=True, timeout=90)
        assert result.returncode == rc, result.stdout[-600:]
        doc = json.loads(result.stdout)
        assert doc["coverage"]["roots"] == len(roots) and doc["rules"] == RULES
        assert doc["status"] == ("REJECT" if rc else "PASS")
        diagnostics(doc["diagnostics"], roots.values() if rc else [])
    s.src.write_text("invalid unstaged edit")
    for a, b, rc in [(0, 1, 1), (0, 2, 0), (1, 2, 0)]:
        ids = [versions[a], versions[b]]
        doc = s.diff(*ids, rc)
        assert not doc["incomplete"] and doc["graph_complete"]
        assert len(doc["records"]) == len(roots)
        if rc:
            reject_tampering(doc, ids)
        for side, revision in (("base", a), ("head", b)):
            diagnostics(doc[side]["diagnostics"], roots.values() if revision == 1 else [])
        for root in roots:
            row = pair(doc, root, root, ["VERIFIED_TO_REJECT"] if rc else [],
                       ["VERIFIED"] if a == 1 else [])
            for key, revision in (("before", a), ("after", b)):
                assert row[key]["public"] == (root != "meter::enqueue")
                assert row[key]["evidence"] == ("violation" if revision == 1 else "verified")
                assert all(row[key]["declared"][k] for k in ("no_alloc", "no_panic"))
            witnesses(row, routes(root), routes(root))
            if rc:
                print(root, "direct + transitive", " -> ".join(roots[root]["path"]), flush=True)
        assert b"meter::enqueue" not in view(doc, ids, roots)
    print("implementation, field Drop, capacity and lazy consumer: 4 losses + 4 holds + 4 restorations")


# Batch independent changes as distinct roots. This keeps both Git snapshots
# complete without exporting and compiling another pair for each scalar edit.
PREVIOUS = ("erase", "weaken", "remove", "rename", "toggle", "reject", "gap", "graph")


def ordinary(stage):
    changed = stage == "changed"
    parts = []
    for name in PREVIOUS:
        attr, body = CONTRACT, "n"
        if changed:
            if name == "erase":
                attr = ""
            if name in ("weaken", "graph"):
                attr = attr.replace("no_alloc, ", "")
            if name == "remove":
                continue
            if name == "rename":
                name = "renamed"
            if name == "toggle":
                attr = '#[cfg(feature="inactive")]\n' + attr
            if name == "reject":
                body = "let _heap = Box::new(n); n"
            if name == "gap":
                body = "n as u8"
        elif stage == "reorder":
            attr = attr.replace("no_alloc, no_panic", "no_panic, no_alloc")
        parts.append(f"{attr}\npub fn {name}(n: u8) -> u8 {{ {body} }}\n")
        if not (name == "toggle" and changed):
            parts.append(callers(name, "n: u8", "n"))
    # Never splice via -> graph from the base onto cross -> via from the head.
    parts.append("""
fn shared(n: u8) { via(n); graph(n); }
fn cycle_a(n: u8, b: bool) { if b { cycle_b(n); } else { shared(n); } }
fn cycle_b(n: u8) { cycle_a(n, false); }
""")
    parts.append("""
fn via(_n: u8) {}
fn cross(n: u8) { via(n); }
fn added(n: u8) { shared(n); }
""" if changed else """
fn via(n: u8) { graph(n); }
fn retired(n: u8) { via(n); }
""")
    return "".join(parts)


def graph_routes(changed):
    root = "meter::graph"
    edges = routes(root)
    shared = ["meter::shared", root]
    edges["meter::shared"] = shared
    edges["meter::cycle_a"] = ["meter::cycle_a", *shared]
    edges["meter::cycle_b"] = ["meter::cycle_b", *edges["meter::cycle_a"]]
    if changed:
        edges["meter::added"] = ["meter::added", *shared]
    else:
        edges["meter::via"] = ["meter::via", root]
        edges["meter::retired"] = ["meter::retired", "meter::via", root]
    return edges


def declarations(s):
    first = s.commit("old controls", ordinary("baseline"))
    other = s.commit("equivalent order", ordinary("reorder"))
    changed = s.commit("independent losses", ordinary("changed"))
    for end in (first, other):
        same = s.diff(first, end, 0)
        assert len(same["records"]) == len(PREVIOUS)
        for name in PREVIOUS:
            root = "meter::" + name
            row = pair(same, root, root)
            assert row["before"]["evidence"] == row["after"]["evidence"] == "verified"
            paths = graph_routes(False) if name == "graph" else routes(root)
            witnesses(row, paths, paths)

    doc = s.diff(first, changed, 1)
    assert doc["graph_complete"] and doc["incomplete"] == ["INCOMPLETE_EVIDENCE"]
    diagnostics(doc["base"]["diagnostics"], [])
    diagnostics(doc["head"]["diagnostics"], [
        issue("meter::reject", ["meter::reject", BOX]),
        issue("meter::gap", ["meter::gap"], "UNSUPPORTED_EXPRESSION", "UNKNOWN")])
    assert len(doc["records"]) == len(PREVIOUS) + 1
    reasons = ("CONTRACT_REMOVED", "NO_ALLOC_REMOVED", "ENTRY_REMOVED", "ENTRY_REMOVED",
               "ENTRY_INACTIVE", "VERIFIED_TO_REJECT", "VERIFIED_TO_UNKNOWN", "NO_ALLOC_REMOVED")
    for name, why in zip(PREVIOUS, reasons, strict=True):
        root = "meter::" + name
        gone = name in ("remove", "rename", "toggle")
        row = pair(doc, root, None if gone else root, [why], match="unmatched" if gone else "exact")
        assert row["before"]["evidence"] == "verified"
        if not gone:
            expected = {"erase": "unverified", "reject": "violation", "gap": "unknown"}
            assert row["after"]["evidence"] == expected.get(name, "verified")
        if name == "graph":
            witnesses(row, graph_routes(False), graph_routes(True))
        else:
            witnesses(row, routes(root), {} if gone else routes(root))
    moved = pair(doc, None, "meter::renamed", gain=["ENTRY_ADDED"], match="added")
    assert moved["after"]["evidence"] == "verified"
    witnesses(moved, {}, routes("meter::renamed"))


def privacy(s):
    from check_diff import BASE, S
    first = s.commit("public baseline", BASE)
    weak = BASE.replace("no_alloc, ", "")
    second = s.commit("remove one guarantee", weak)
    third = s.commit("replace private implementation", weak.replace("helper(n: u8) -> u8 { n }",
                                                                    "internal(_n: u8) -> u8 { 0 }"))
    assert second != third
    policy = s.lab.work / "public.json"
    policy.write_bytes(encode(dict(symbols=[S], bindings=[], paths=[], terminals=[],
                                   numeric_actions=False, boundaries=[])))
    s.env.update(CORE_PUBLIC_POLICY=str(policy), CORE_AGENT_SCHEMA="core.diff.v1")
    s.src.write_text("invalid unstaged edit")
    views = []
    for end in (second, third):
        ids = [first, end]
        doc = s.diff(*ids, 1)
        assert len(doc["records"]) == 1 and not doc["incomplete"]
        row = pair(doc, S, S, ["NO_ALLOC_REMOVED"])
        paths = {"meter::store": ["meter::store", S],
                 "meter::save": ["meter::save", "meter::store", S]}
        witnesses(row, paths, paths)
        args = ["diff", "--base", first, "--head", end, "--rules", RULES]
        pr = s.invoke([*args, "--pr"], 1)
        actual = s.invoke(args, 1, cli=[sys.executable, "-B", BROKER])
        assert encode(json.loads(actual)) == view(doc, ids, {S})
        assert pr.decode().splitlines() == [
            "### Core S · REGRESSION", "",
            "Committed revisions only · strict L1 · L2 not run · filtered view",
            f"- {S} · regressions · NO_ALLOC_REMOVED"]
        views.append((pr, actual))
    assert views[0] == views[1]
    no_loss = s.diff(second, third, 0)
    witnesses(pair(no_loss, S, S), paths, paths)
    stronger = s.diff(second, first, 0)
    witnesses(pair(stronger, S, S, gain=["NO_ALLOC_ADDED"]), paths, paths)

    # Identical source, crate name and signature, but a different Cargo package.
    lock = s.app / "Cargo.lock"
    orig, toml = lock.read_bytes(), s.toml.read_bytes()
    lock.write_bytes(orig.replace(b'name = "meter"', b'name = "meter-alt"'))
    s.toml.write_bytes(toml.replace(b'name = "meter"', b'name = "meter-alt"') + b'\n[lib]\nname = "meter"\n')
    switched = s.commit("different package", BASE)
    mismatch = s.diff(first, switched, 2)
    assert mismatch["incomplete"] == ["AMBIGUOUS_ENTRY"] and len(mismatch["records"]) == 2
    old = pair(mismatch, S, None, review=["AMBIGUOUS_ENTRY"], match="unmatched")
    added = pair(mismatch, None, S, gain=["ENTRY_ADDED"], match="added")
    assert old["before"]["scope"]["package"] == "meter"
    assert added["after"]["scope"]["package"] == "meter-alt"
    witnesses(old, paths, {})
    witnesses(added, {}, paths)
    lock.write_bytes(orig)
    s.toml.write_bytes(toml)
    return first


def adapters(s):
    original = (ROOT / "examples/starter/src/lib.rs").read_text()
    body = original + callers("spend", "m: &mut Meter, n: u8", "m, n")
    ref = s.commit("reference adapter", body)
    toml = s.toml.read_bytes()
    tests = sha("".join(f"{sha(p.read_bytes())}  {p.relative_to(s.app/'tests').as_posix()}\n"
                        for p in sorted((s.app/'tests').rglob("*.rs"))).encode())
    binding = f"""
[[workspace.metadata.core.l2_bindings]]
symbol = "meter::spend"
package = "meter"
entry = "use_units"
mode = "invariant"
protocol = 2
target = "core_verify"
clauses = ["ensures (on_err , unchanged (meter))"]
tests_sha256 = "{tests}"
""".encode()

    def verify(end, reason, status, mode):
        doc = s.diff(ref, end, int(bool(reason)))
        assert len(doc["records"]) == 1
        row = pair(doc, SPEND, SPEND, [reason] if reason else [],
                   match="exact" if reason == "ADAPTER_REBOUND" else "stable_id")
        assert row["before"]["evidence"] == row["after"]["evidence"] == "verified"
        witnesses(row, routes(SPEND), routes(SPEND))
        old, new = (row[k]["behavior"] for k in ("before", "after"))
        assert (old["mode"], old["status"], old["tests"]) == ("reference", "declared", tests)
        assert (new["status"], new["mode"]) == (status, mode)
        assert new["tests"] == (tests if mode else None)

    verify(s.commit("unchanged reference", body + "\n"), None, "declared", "reference")
    verify(s.commit("rebind", body.replace("entry(use_units)", "entry(spend_units)")),
           "ADAPTER_REBOUND", "declared", "reference")
    s.toml.write_bytes(toml + binding)
    verify(s.commit("invariant", body), "REFERENCE_REMOVED", "declared", "invariant")
    s.toml.write_bytes(toml + binding.replace(b"protocol = 2", b"protocol = 1"))
    verify(s.commit("bad protocol"), "BINDING_INVALID", "invalid", None)
    # Disable implicit test discovery as well as the explicit adapter.
    plain = toml.split(b"[[test]]")[0]
    s.toml.write_bytes(plain.replace(b"[package]", b"[package]\nautotests = false"))
    verify(s.commit("adapter removed"), "ADAPTER_REMOVED", "absent", None)
    s.toml.write_bytes(toml)


def trusted(s):
    # Authorize the immutable, public invoice provider in the isolated Lab only.
    lab = s.lab
    m = json.loads(lab.run("cargo", "metadata", "--frozen", "--format-version=1").stdout)
    dep = next(p for p in m["packages"] if p["name"] == "exchange-quote")
    feat = next(n["features"] for n in m["resolve"]["nodes"] if n["id"] == dep["id"])
    actual = [m["workspace_members"][0], dep["id"], dep["version"], tree(lab.provider), feat]
    config = dict(package=None, target=None, features=[], profile="dev", rules=RULES, schema="core.agent.v3")
    lab.install({r["id"]: dict(digest=sha(encode([r, actual, config])), roots=r["roots"], expires=r["expires"])
                 for r in m["metadata"]["core"]["trusted_boundary"]})
    price = lab.app / "src/pricing.rs"
    body = price.read_text() + callers("quote", "n: u32", "n")
    price.write_text(body.replace("rates::basis(amount)", "amount"))
    first = s.commit("internal pricing")
    price.write_text(body)
    second = s.commit("approved provider")
    doc = s.diff(first, second, 1, cwd=lab.app)
    row = pair(doc, QUOTE, QUOTE, ["TRUST_CHANGED", "VERIFIED_TO_TRUSTED"])
    assert row["before"]["evidence"] == "verified" and row["after"]["evidence"] == "trusted_boundary"
    assert row["after"]["trust"][0]["id"] == "pricing.rate.v1"
    receipt = "invoice_import::report::receipt"
    paths = {**routes(QUOTE), receipt: [receipt, QUOTE]}
    witnesses(row, paths, paths)
    # An approved T is complete conditional evidence. Its external graph remains opaque.
    assert not doc["graph_complete"] and doc["incomplete"] == ["INCOMPLETE_GRAPH"]
    # No complete projection is possible for an unchanged conditional root.
    same = s.diff(second, second, 2, cwd=lab.app)
    witnesses(pair(same, QUOTE, QUOTE), paths, paths)


def unavailable(s, first):
    sentinel = s.lab.work / "must-not-run"
    script = s.app / "build.rs"
    script.write_text('fn main(){std::fs::write(r"' + str(sentinel) + '",b"").unwrap();}')
    s.git("add", "examples/starter/build.rs")
    blocked = s.commit("unapproved build")
    d = s.diff(blocked, first, 2)
    assert not d["records"] and not sentinel.exists()
    assert d["incomplete"] == ["UNAPPROVED_BUILD"], d["incomplete"]
    shallow = s.lab.work / "shallow"
    s.git("clone", "-q", "--depth=1", s.repo.as_uri(), str(shallow))
    missing = json.loads(s.invoke(["diff", "--base", first, "--rules", RULES, "--json"], 2,
                                  cwd=shallow, tree_root=shallow))
    assert missing["incomplete"] == ["REVISION_UNAVAILABLE"] and not missing["records"]
    view(missing, [None, blocked], set())
    for flag in ("--snapshot", "--apply", "--advisory"):
        error = json.loads(s.invoke(["diff", "--base", first, "--rules", RULES, "--json", flag], 3))
        assert error["status"] == "ERROR" and "rules" not in error and error["incomplete"] == ["DIFF_ARGUMENT"] and error["exit_code"] == 3


def prior(s):
    declarations(s)
    first = privacy(s)
    adapters(s)
    trusted(s)
    unavailable(s, first)
    print("declarations, identity, evidence, adapters, graph, gains, isolation: 7 controls passed")


def releases(s):
    # Obtain only the two local release commits. No checkout, network or
    # credentials. A shallow source repository cannot supply this control.
    refs = ["867d4cb140593c4f7122aabd991883feb4cae2ae", "b6955e5ec9ca940d7c6657ba9a2db6cfcfaee6e7"]
    repo = s.lab.work / "releases"
    repo.mkdir()
    s.git("init", "-q", cwd=repo)
    s.git("fetch", "-q", "--no-tags", "--depth=1", str(ROOT), *refs, cwd=repo)
    doc = s.diff(*refs, 0, cwd=repo, tree_root=repo, manifest="examples/starter/Cargo.toml")
    assert len(doc["records"]) == 1
    row = pair(doc, SPEND, SPEND, match="stable_id")
    witnesses(row, {}, {})
    for key in ("before", "after"):
        assert row[key]["entry"] == "use_units" and row[key]["evidence"] == "verified"
        assert row[key]["behavior"]["mode"] == "reference"
    print("historical starter: both release revisions retain use_units")


def main():
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="new four controls only")
    mode.add_argument("--historical", action="store_true", help="also check two real release commits")
    args = parser.parse_args()
    cli = args.cli or shutil.which("cargo-core")
    if not cli:
        parser.error("build cargo-core first and pass --cli or add it to PATH")
    os.environ["CARGO_NET_OFFLINE"] = "true"
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as folder:
        s = Suite(Path(folder).resolve(), Path(cli))
        modern(s)
        if not args.demo:
            prior(s)
            if args.historical:
                releases(s)
    print("M5", "4" if args.demo else "7 + 4", "Git controls passed in",
          round(time.monotonic() - start, 3), "seconds")


if __name__ == "__main__":
    main()
