"""G5 public demo. Offline, local Git revisions only. No user checkout operations."""
import hashlib
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from v04.mixed.lab import Lab, ROOT, QUOTE, encode, sha, tree

BASE = """#[core_contracts::contract(no_alloc, no_panic)]
pub fn write_page(n: u8) -> u8 { n }
pub fn store(n: u8) -> u8 { write_page(n) }
pub fn save(n: u8) -> u8 { store(n) }
fn helper(n: u8) -> u8 { n }
"""
S = "meter::write_page"
BROKER = ROOT / "skills/core-rust/scripts/agent.py"


def files(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
            for p in root.rglob("*") if p.is_file()}


def assert_unchanged(before, after, returncode):
    """Report only relative fixture paths, never contents or local roots."""
    if before == after:
        return
    changed = {"added": [], "removed": [], "mtime_only": [], "content": []}
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            kind = "added"
        elif path not in after:
            kind = "removed"
        elif before[path][1] != after[path][1]:
            kind = "content"
        elif before[path][0] != after[path][0]:
            kind = "mtime_only"
        else:
            continue
        changed[kind].append(path.as_posix())
    raise AssertionError(f"Git tree or index written: returncode={returncode} {json.dumps(changed)}")


def main(temp):
    lab = Lab(temp / "lab", Path(shutil.which("cargo-core")))
    repo = lab.work / "repo"
    app = repo / "examples/starter"
    shutil.copytree(ROOT / "examples/starter", app, ignore=shutil.ignore_patterns("target"))
    src = app / "src/lib.rs"
    policy = temp / "grants.json"
    policy.write_bytes(encode(dict(symbols=[S, "meter::store", "meter::save"], bindings=[], paths=[],
                                  terminals=[], numeric_actions=False, boundaries=[])))
    env = dict(lab.env, CORE_PUBLIC_POLICY=str(policy), CORE_AGENT_SCHEMA="core.diff.v1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
                                        "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                                        "-c", "user.email=fixture@example.invalid", *args],
                                       cwd=repo, env=env, text=True).strip()

    def commit(subject, body=None):
        if body is not None:
            src.write_bytes(body.encode())
        git("add", "-A")
        git("commit", "-qm", subject)
        return git("rev-parse", "HEAD")

    def invoke(args, rc, cwd=app, cli=None):
        before = files(repo)
        p = subprocess.run([*(cli or [lab.cli]), *args], cwd=cwd, env=env,
                           capture_output=True, timeout=90)
        assert_unchanged(before, files(repo), p.returncode)
        assert p.returncode == rc, (rc, p.returncode, p.stdout[-480:], p.stderr[-160:])
        return p.stdout

    def diff(base, head, rc, cwd=app, *, version="v1.0"):
        wire = invoke(["diff", "--base", base, "--head", head, "--rules", version, "--json"], rc, cwd)
        d = json.loads(wire)
        assert d["rules"] == version and d["schema"] == "core.diff.v1" and d["exit_code"] == rc and not d["includes_uncommitted"]
        assert d["base"]["commit"] == base and d["head"]["commit"] == head
        print("revisions", base, head, "exit", rc, d["incomplete"], flush=True)
        return d

    def rows(d):
        return {r["before"]["symbol"]: r for r in d["records"] if r["before"]}

    git("init", "-q")
    before = commit("public starting point", BASE)
    weaker = BASE.replace("no_alloc, ", "")
    after = commit("delete no_alloc", weaker)
    src.write_text("invalid uncommitted Rust")
    doc = diff(before, after, 1)
    change = rows(doc)[S]
    assert change["regressions"] == ["NO_ALLOC_REMOVED"] and not doc["incomplete"]
    assert change["before"]["evidence"] == change["after"]["evidence"] == "verified"
    for rev in ("base", "head"):
        assert {c["symbol"]: c[rev] for c in change["impact"]} == {
            "meter::store": ["meter::store", S], "meter::save": ["meter::save", "meter::store", S]}
    print("verified -> verified, NO_ALLOC_REMOVED, meter::save -> meter::store ->", S, flush=True)
    if "--demo" in sys.argv:
        print(invoke(["diff", "--base", before], 1).decode())
        return

    dev = diff(before, after, 1, version="v0.8")
    current = diff(before, after, 1, version="v0.8")
    default = json.loads(invoke(["diff", "--base", before, "--head", after, "--json"], 1))
    assert default["rules"] == "v0.8" and rows(default)[S]["regressions"] == ["NO_ALLOC_REMOVED"]
    # Each invocation uses fresh paths in Cargo package IDs and snapshot hashes.
    # Compare the bound inputs and the full public result across invocations.
    for side in ("base", "head"):
        for key in ("commit", "tools", "lock", "config", "coverage", "graph_complete"):
            assert default[side][key] == current[side][key]
    project = runpy.run_path(str(BROKER))["diff_projection"]
    assert project(default, [before, after], {"symbols": {S}}, 1, "v0.8") == project(
        current, [before, after], {"symbols": {S}}, 1, "v0.8")
    for raw, version in ((doc, "v0.8"), (dev, "v1.0")):
        assert rows(raw)[S]["regressions"] == ["NO_ALLOC_REMOVED"]
        assert all(raw[side]["snapshot"] != (doc if raw is dev else dev)[side]["snapshot"]
                   for side in ("base", "head"))
        try:
            project(raw, [before, after], {"symbols": {S}}, 1, version)
        except ValueError:
            continue
        raise AssertionError("cross-rule diff receipt accepted")

    def views(version):
        args = ["diff", "--base", before, "--rules", version]
        pr = invoke([*args, "--pr"], 1)
        public = invoke(args, 1, cli=[sys.executable, "-B", BROKER])
        assert json.loads(public)["rules"] == version
        for output in [pr, public]:
            assert S.encode() in output and b"NO_ALLOC_REMOVED" in output
            assert not any(v in output for v in [b"helper", b"internal", b"warning", b"snapshot",
                                                 b"package_id", b"Cargo.toml", before.encode()])
        return pr, public

    original = {v: views(v) for v in ("v1.0", "v0.8")}
    commit("different private names", weaker.replace("helper", "internal"))
    assert original == {v: views(v) for v in original}
    same = diff(before, before, 0)
    assert not rows(same)[S]["regressions"]
    stronger = commit("add and reorder", BASE.replace("no_alloc, no_panic", "no_panic, no_alloc"))
    assert rows(diff(after, stronger, 0))[S]["additions"] == ["NO_ALLOC_ADDED"]
    unmarked = commit("delete final annotation", BASE.split("\n", 1)[1])
    assert rows(diff(before, unmarked, 1))[S]["regressions"] == ["CONTRACT_REMOVED"]
    lost = commit("delete function", "pub fn spare() {}\n")
    assert rows(diff(before, lost, 1))[S]["regressions"] == ["ENTRY_REMOVED"]
    renamed = commit("rename", BASE.replace("write_page", "store_page"))
    moved = diff(before, renamed, 1)
    assert [r["match"] for r in moved["records"]] == ["unmatched", "added"]
    disabled = commit("feature gate", '#[cfg(feature="inactive")]\n' + BASE.split("pub fn store")[0])
    assert rows(diff(before, disabled, 1))[S]["regressions"] == ["ENTRY_INACTIVE"]
    violation = commit("allocate", BASE.replace("{ n }", "{ let _heap = Box::new(n); n }", 1))
    assert rows(diff(before, violation, 1))[S]["regressions"] == ["VERIFIED_TO_REJECT"]
    unknown = commit("unknown", BASE.replace("{ n }", "{ n.reverse_bits() }", 1))
    gap = diff(before, unknown, 1)
    assert rows(gap)[S]["regressions"] == ["VERIFIED_TO_UNKNOWN"] and gap["incomplete"]
    src.write_bytes((ROOT / "examples/starter/src/lib.rs").read_bytes())
    ref = commit("reference adapter")
    adapter = app / "tests/core_verify.rs"
    manifest = app / "Cargo.toml"
    # Metadata only. The adapter program isn't run and can't attest behavior.
    original_manifest = manifest.read_bytes()
    tests = sha("".join(f"{sha(p.read_bytes())}  {p.relative_to(app/'tests').as_posix()}\n"
                        for p in sorted((app/'tests').rglob("*.rs"))).encode())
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
    manifest.write_bytes(original_manifest + binding)
    lightweight = commit("declare invariant")
    loss = rows(diff(ref, lightweight, 1))["meter::spend"]
    assert loss["regressions"] == ["REFERENCE_REMOVED"] and loss["after"]["behavior"]["executed"] is False
    manifest.write_bytes(original_manifest + binding.replace(b"protocol = 2", b"protocol = 1"))
    invalid = commit("invalid protocol")
    assert rows(diff(ref, invalid, 1))["meter::spend"]["regressions"] == ["BINDING_INVALID"]
    manifest.write_bytes(original_manifest)
    adapter.rename(adapter.with_suffix(".txt"))
    dangling = commit("dangling test target")
    assert diff(dangling, ref, 2)["incomplete"]
    manifest.write_bytes(manifest.read_bytes().split(b"[[test]]")[0])
    removed = commit("adapter removed")
    assert "ADAPTER_REMOVED" in rows(diff(ref, removed, 1))["meter::spend"]["regressions"]
    script = app / "build.rs"
    sentinel = temp / "should-not-run"
    script.write_text('fn main(){std::fs::write(r"'+str(sentinel)+'",b"").unwrap();}')
    blocked = commit("unapproved build")
    assert diff(blocked, before, 2)["incomplete"] and not sentinel.exists()
    shallow = temp / "shallow"
    git("clone", "-q", "--depth=1", repo.as_uri(), str(shallow))
    missing = json.loads(invoke(["diff","--base",before,"--rules","v1.0","--json"],2,shallow))
    assert missing["incomplete"] == ["REVISION_UNAVAILABLE"]
    for flag in ["--advisory", "--apply", "--snapshot"]:
        assert json.loads(invoke(["diff","--base",before,"--rules","v1.0","--json",flag],3))["status"]=="ERROR"

    # Approve precisely the public test provider for this isolated account.
    m = json.loads(lab.run("cargo", "metadata", "--frozen", "--format-version=1").stdout)
    dep = next(p for p in m["packages"] if p["name"] == "exchange-quote")
    feat = next(n["features"] for n in m["resolve"]["nodes"] if n["id"] == dep["id"])
    actual = [m["workspace_members"][0], dep["id"], dep["version"], tree(lab.provider), feat]
    select = dict(package=None, target=None, features=[], profile="dev", rules="v1.0", schema="core.agent.v3")
    lab.install({r["id"]: dict(digest=sha(encode([r, actual, select])),roots=r["roots"],expires=r["expires"])
                 for r in m["metadata"]["core"]["trusted_boundary"]})
    price = lab.app / "src/pricing.rs"
    original = price.read_bytes()
    price.write_bytes(original.replace(b"rates::basis(amount)", b"amount"))
    independent = commit("internal pricing")
    price.write_bytes(original)
    conditional = commit("approved provider")
    row = rows(diff(independent, conditional, 1, lab.app))[QUOTE]
    assert row["regressions"] == ["TRUST_CHANGED", "VERIFIED_TO_TRUSTED"]
    assert row["after"]["trust"][0]["id"] == "pricing.rate.v1"
    assert not any(r["after"] and r["after"]["behavior"]["executed"] for r in doc["records"])
    print("G5 public checks passed")


if __name__ == "__main__":
    assert __debug__
    os.environ["CARGO_NET_OFFLINE"] = "true"
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as directory:
        main(Path(directory).resolve())
    print("seconds", round(time.monotonic() - start, 2))
