"""Committed-only comparisons on a host-owned fixture. No subject-supplied tools."""
import json
from board import BASE, FILES, PREFIX, SOURCE, SOURCES, TARGETS, encode, sha
from trial import LOCK, MANIFEST, REPAIR, emit
from g4.pr import VERDICTS, project
from pr_gate import STATES, combine, git, require, run, verify_inputs

PAIRS = (
    ("saved", "locked", 1, "front", "VERIFIED_TO_TRUSTED"),
    ("saved", "opaque", 1, "front", "VERIFIED_TO_UNKNOWN"),
    ("saved", "bounds", 1, "peek", "VERIFIED_TO_REJECT"),
    ("saved", "endian", 1, "Field::decode", "VERIFIED_TO_REJECT"),
    ("saved", "copy", 1, "Field::encode", "VERIFIED_TO_REJECT"),
    ("saved", "lost", 1, "Field::encode", "CONTRACT_REMOVED"),
    ("opaque", "opaque", 2, None, None),
    ("bounds", "restore", 0, None, None),
    ("restore", "same", 0, None, None),
)


def identity(q):
    require(all(p.is_file() and not p.is_symlink() and not p.resolve().is_relative_to(q.repo)
                for p in (q.cli, q.lab.policy)))
    return dict(tool=sha(q.cli.read_bytes()), sdk=sha(encode(REPAIR["sdk"])), approval=sha(q.lab.policy.read_bytes()))


def compare(q, pin, t, before, after):
    require(identity(q) == pin and t in TARGETS)
    ids = [q.commits[before], q.commits[after]]
    env = dict(q.env, GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    verify_inputs(q.repo, env, ids, "examples/event-board/logic/Cargo.toml")
    for oid, key in zip(ids, (before, after)):
        for name, tree in REPAIR["sdk"].items():
            require(git(q.repo, env, "rev-parse", oid+":crates/"+name).strip().decode() == tree)
        # Compare the complete tracked input set, including toolchain, lock and provider.
        tree = git(q.repo, env, "ls-tree", "-r", "--name-only", oid+":examples/event-board").decode()
        require(sorted(tree.splitlines()) == sorted(FILES))
        expected = dict(REPAIR["inputs"])
        expected[SOURCE] = LOCK["variants"].get(key, LOCK["variants"]["saved"])
        require(all(sha(git(q.repo, env, "show", oid+":examples/event-board/"+p)) == v
                    for p, v in expected.items()))
    args = [q.cli, "diff", "--base", ids[0], "--head", ids[1], "--manifest-path", MANIFEST,
            "--rules", "v1.0", "--target", t, "-p", "logic", "--lib", "--features", "proof"]
    p = run(args+["--json"], q.repo, env)
    doc = json.loads(p.stdout)
    require(doc["schema"] == "core.diff.v1" and doc["includes_uncommitted"] is False
            and doc["exit_code"] == p.returncode and doc["rules"] == "v1.0")
    for side, key, oid in zip(("base", "head"), (before, after), ids):
        s = doc[side]
        cold = q.docs[t, key if key in SOURCES else "saved"]
        require(s["commit"] == oid and s["l2"]["executed"] is False and s["tools"]["platform"]["triple"] == t)
        require(s["coverage"]["scope"] == cold["coverage"]["scope"] and set(s["roots"]) == set(cold["roots"]))
        for name, row in s["roots"].items():
            require(all(row[k] == cold["roots"][name][k] for k in ("grade", "evidence", "boundaries", "reasons")))
    require(p.returncode == combine([int(any(r["regressions"] for r in doc["records"])),
                                     2 if doc["incomplete"] or not doc["graph_complete"] else 0]))
    require(identity(q) == pin)
    return doc, args


def check(q):
    pin = dict(tool=q.tool, sdk=sha(encode(REPAIR["sdk"])), approval=sha(q.lab.policy.read_bytes()))
    emit("pins", **pin)
    for k in pin:
        try:
            compare(q, dict(pin, **{k: "0"*64}), next(iter(TARGETS)), "saved", "locked")
        except ValueError:
            continue
        raise AssertionError(k)
    q.source('compile_error!("uncommitted");\n')
    results = {}
    try:
        for t in TARGETS:
            for a, b, rc, name, reason in PAIRS:
                d, args = compare(q, pin, t, a, b)
                minimal = project(d, set())
                losses = [(r["before"]["symbol"], x) for r in d["records"] if r["before"] for x in r["regressions"]]
                emit("pair", target=t, labels=[a, b], exit=d["exit_code"], losses=losses,
                     minimal=list(minimal), incomplete=d["incomplete"], graph=d["graph_complete"], l2=False, uncommitted=False, receipt=sha(encode(d)))
                assert minimal == {"verdict": VERDICTS[rc]}
                if rc == 0:
                    assert d["graph_complete"] and not d["incomplete"] and not losses
                if reason:
                    assert (PREFIX+name, reason) in losses
                if b == "locked":
                    results[t] = project(d, {PREFIX+"front"})
                if b == "bounds":
                    row, = [r for r in d["records"] if r["before"] and r["before"]["symbol"] == PREFIX+"peek"]
                    assert any(x.get("head") == [PREFIX+"front", PREFIX+"peek"] for x in row["impact"])
                    p = run(args+["--pr"], q.repo, q.env)
                    assert p.returncode == 1 and p.stdout.splitlines()[0] == ("### Core S · "+STATES[1]).encode()
                    assert PREFIX.encode() not in p.stdout
                    assert run(args+["--pr", "--json"], q.repo, q.env).returncode == 3
            for n, val in enumerate((3, 1, 2, 0)):
                for lower in (3, 1, 2, 0)[n:]:
                    assert combine([val, lower]) == combine([lower, val]) == val
            emit("priority", target=t, order=[3, 1, 2, 0], hidden=True, pins_denied=3)
    finally:
        q.source(BASE)
    return results
