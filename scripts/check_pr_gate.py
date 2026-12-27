"""Exercise the trusted entry point on local, disposable public Git objects."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

from check_m5_diff import Suite, F, encode, files, assert_unchanged
import pr_gate as gate

RULE = "v0.6"
POLICY = dict(symbols=["meter::enqueue"], paths=[], terminals=[], bindings=[],
              boundaries=[], numeric_actions=False)
HOSTILE = "$(echo do-not-run) & echo ignored"
MANIFEST = "examples/starter/Cargo.toml"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(temp):
    cli = Path(shutil.which("cargo-core")).resolve()
    s = Suite(temp, cli)

    def source(name):
        text = (F / name / "input.rs").read_text(encoding="utf-8")
        return text.replace("fn enqueue(", "pub fn enqueue(").replace("struct Buffer", "pub struct Buffer")

    grant = temp / "operator.json"
    grant.write_bytes(encode(POLICY))
    good = source("enqueue")
    bad = source("unguarded")
    base = s.commit("guarded", good)
    after = s.commit(HOSTILE, bad)
    renamed = s.commit("private replacement", bad + "\nfn invisible() {}\n")
    unknown = s.commit("dynamic", source("dynamic-helper"))
    other = "\n#[core_contracts::contract(no_alloc)]\npub fn another(v:&mut Vec<u8>){v.push(9);}\n"
    mixed = s.commit("dynamic plus independent violation", source("dynamic-helper") + other)
    restored = s.commit("restore", good)
    env = dict(s.env, CORE_CLI=str(cli), CORE_CLI_SHA256=sha(cli.read_bytes()),
               CORE_PUBLIC_POLICY=str(grant), CORE_POLICY_SHA256=sha(grant.read_bytes()),
               CORE_MANIFEST=MANIFEST, PR_TITLE=HOSTILE)
    s.src.write_bytes(b"THIS IS AN UNCOMMITTED EDIT")
    results = {}

    def invoke(label, a, b, code, repo=None, **extra):
        root = repo or s.repo
        variables = dict(env, BASE_SHA=a, HEAD_SHA=b, **extra)
        variables = {k: v for k, v in variables.items() if v is not None}
        before = files(root)
        p = subprocess.run([sys.executable, "-IB", str(Path(gate.__file__).resolve())],
                           env=variables, cwd=root, capture_output=True, timeout=330)
        assert_unchanged(before, files(root), p.returncode)
        assert p.returncode == code and not p.stderr, (label, p.returncode, sha(p.stderr))
        assert p.stdout.startswith(("### Core S · " + gate.STATES[code]).encode()), label
        for secret in [HOSTILE, "invisible", "meter::another", "Cargo.toml", a, b, str(root)]:
            if secret:
                assert secret.encode() not in p.stdout
        assert label not in results
        results[label] = code
        print("gate", label, code, flush=True)
        return p.stdout

    original = invoke("guard-deleted", base, after, 1)
    assert b"meter::enqueue" in original
    assert original == invoke("private-replaced", base, renamed, 1)
    assert b"meter::" not in invoke("ungranted", base, after, 1, CORE_PUBLIC_POLICY=None, CORE_POLICY_SHA256=None)
    invoke("restored", base, restored, 0)
    invoke("unknown", unknown, unknown, 2)
    # An unchanged unknown plus a newly violating root must retain both facts.
    assert b"Evidence incomplete" in invoke("regression-and-gap", unknown, mixed, 1)
    invoke("missing-base", "0" * 40, after, 3)
    invoke("invalid-sha", HOSTILE, after, 3)
    invoke("bad-cli", base, after, 3, CORE_CLI_SHA256="a" * 64)
    invoke("untrusted-event", base, after, 3, GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request_target")
    invoke("wrong-workflow", base, after, 3, GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request",
           GITHUB_WORKFLOW_REF="from-pr", CORE_REQUIRED_WORKFLOW="controlled")
    inside = s.repo / "operator.json"
    inside.write_bytes(grant.read_bytes())
    invoke("repo-policy", base, after, 3, CORE_PUBLIC_POLICY=str(inside))
    invoke("relative-policy", base, after, 3, CORE_PUBLIC_POLICY="../operator.json")
    invoke("unbound-policy", base, after, 3, CORE_POLICY_SHA256=None)
    grant.write_bytes(encode(dict(POLICY, symbols=["meter::another"])))
    invoke("changed-policy", base, after, 3)
    grant.write_bytes(b'{"symbols":[],"symbols":[]}')
    invoke("invalid-policy", base, after, 3, CORE_POLICY_SHA256=sha(grant.read_bytes()))
    grant.write_bytes(encode(POLICY))
    # Use an NTFS directory junction on Windows, including when developer mode is off.
    redirect = temp / "redirect"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", redirect, s.repo], check=True,
                       stdout=subprocess.DEVNULL)
    else:
        redirect.symlink_to(s.repo, target_is_directory=True)
    invoke("link-to-repo", base, after, 3, CORE_PUBLIC_POLICY=str(redirect / inside.name))
    if os.name == "nt":
        redirect.rmdir()
    else:
        redirect.unlink()
    # A swap after the subprocess starts must not publish the earlier grant.
    initial = gate.read_grant(s.repo, str(grant), env["CORE_POLICY_SHA256"])
    grant.write_bytes(b"{}")
    try:
        gate.read_grant(s.repo, str(grant), env["CORE_POLICY_SHA256"])
    except ValueError:
        pass
    else:
        raise AssertionError("changed grant")
    grant.write_bytes(initial[0])
    shallow = temp / "shallow"
    s.git("clone", "-q", "--depth=1", s.repo.as_uri(), str(shallow))
    invoke("shallow", restored, restored, 3, repo=shallow)
    s.src.write_bytes(good.encode())
    marker = temp / "unauthorized"
    for label, rel in [("hostile-path", "examples/starter/src/$(echo ignored).rs"),
                       ("workflow", ".github/workflows/untrusted.yml"),
                       ("build-hook", "examples/starter/build.rs"),
                       ("cargo-config", ".cargo/config.toml")]:
        path = s.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fn main(){std::fs::write(r"' + str(marker) + '",b"").unwrap();}', encoding="utf-8")
        s.git("add", "--", rel)
        end = s.commit(label)
        invoke(label, restored, end, 3)
        assert not marker.exists()
        s.git("rm", "-q", "--", rel)
        restored = s.commit("remove control")
    return results


def main():
    assert __debug__
    combos = list(itertools.product(range(4), repeat=3))
    for v in combos:
        expected = 3 if 3 in v else 1 if 1 in v else 2 if 2 in v else 0
        assert gate.combine(v) == expected
    with tempfile.TemporaryDirectory() as t:
        results = fixture(Path(t).resolve())
    if os.environ.get("CORE_G5_OUT"):
        with (Path(os.environ["CORE_G5_OUT"]) / "pr.json").open("x") as f:
            json.dump(dict(cases=results, combinations=len(combos), rules=RULE), f, indent=2)
    print("PR gate", len(results), "cases,", len(combos), "priority tuples, zero unauthorized writes")


if __name__ == "__main__":
    main()
