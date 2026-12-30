#!/usr/bin/env python3
"""Offline v0.8 public pilot replay (Python 3.12+, Git, Rust and cached SDK).

Run python3 -Bu scripts/v06/reproduce.py --binary target/debug/cargo-core
    --archives DIR [--archives DIR ...]
Only the eight pinned .crate files are selected. Builds, upstream tests,
annotations, local receipts and the two Git revisions live in a temporary tree.
"""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

DOC = Path(__file__).resolve().parents[2] / "docs/v0.6"
sys.path.insert(0, str(DOC))
import baseline as m0
from v05 import public as pkg
from v05.public import require, sha
from check_diff import assert_unchanged, files
from published import sdk_08

RULE = "v0.8"
SCHEMA = "core.agent.v3"
BEZIER = "simple-bezier-easing-0.1.1"
GET, CAST, CURVE = ("simple_bezier_easing::" + s for s in ("get_t_for_x", "de_casteljau", "bezier"))
PINS = {
    "pilots.json": "5b3be0814211ebc38ab0142e92abfe1c4e51fce432c5882adcee3cf47b42619c",
    "tables/m41-roots.csv": "d10bc843b3b432f7f02f0009849dd3e13464fcf38d73512a903f9f74d8691a0f",
    "tables/m41-pkg.csv": "bf45f73759e8b66e5a9264b53cb96d3996703e6571b340a163159234a914c6d3",
    "tables/m41-projects.csv": "70e1eae66ac1fd9969e0e0135b184473f1f97ed31343884bbe81523df6aef404",
}


def table(name):
    with (DOC / "tables" / f"m41-{name}.csv").open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def archives(directories, projects):
    expected = {name: meta["archive"] for name, meta in projects.items()}
    expected[pkg.ARCHIVE] = pkg.SHA
    pending = {name + ".crate" for name in expected}
    found = {}
    for root in directories:
        require(root.is_dir(), "invalid --archives directory")
        for folder, _, names in os.walk(root):
            for filename in pending.intersection(names):
                path = Path(folder) / filename
                if path.is_file() and not path.is_symlink() and sha(path) == expected[path.stem]:
                    found[path.stem] = path
                    pending.remove(filename)
            if not pending:
                return found
    raise ValueError("missing or mismatched pinned archives: " + ", ".join(sorted(pending)))


def addition(policy, archived=False):
    value = policy["addition"]
    require(value.count('version = "=0.5.0"') == 1, "SDK addition drift")
    version = "0.8.0" if archived else "1.0.0"
    return value.replace('version = "=0.5.0"', f'version = "={version}"')


def original_lock(path, archived=False):
    import hashlib
    version = b"0.8.0" if archived else b"1.0.0"
    canonical, n = re.subn(rb'(name = "core-(?:spec|contracts)"\nversion = ")' + re.escape(version) + b'"',
                           rb'\g<1>0.5.0"', path.read_bytes())
    require(n == 2, "SDK closure changed")
    return hashlib.sha256(canonical).hexdigest()


def project(base, env, folder, archive, name, meta, policy, archived=False):
    import shutil
    app = m0.unpack(archive, name, meta["archive"], base)
    folder.mkdir()
    require(sha(app / "Cargo.toml") == meta["manifest"]
            and json.loads((app / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"]
            == meta["revision"], "source mismatch")
    lock = app / "Cargo.lock"
    generate = ["cargo", "generate-lockfile", "--offline"]
    if not lock.exists():
        m0.execute(generate, app, env, folder / "original-lock")
    require(sha(lock) == meta["pristine_lock"], "original lock mismatch")
    roots = m0.selection(app, meta)
    before = m0.inputs(app)
    tests = m0.native(app, env, folder, "native", meta)
    require(m0.inputs(app) == before, "native input drift")
    marked = base / ("marked-" + name)
    shutil.copytree(app, marked)
    m0.patch(marked, before, addition(policy, archived), roots)
    m0.execute(generate, marked, env, folder / "annotated-lock")
    require(original_lock(marked / "Cargo.lock", archived) == meta["marked_lock"], "SDK lock mismatch")
    annotated = m0.inputs(marked)
    require(m0.native(marked, env, folder, "marked", meta) == tests, "native count drift")
    require(m0.inputs(marked) == annotated, "annotated inputs changed")
    m0.dump(folder / "ready.json", tests)
    return marked, roots, tests, annotated



def evidence(app, env, folder, roots, policy):
    require(policy["rules"] == RULE, "unexpected rule")
    row = m0.evidence(app, env, folder, roots, policy)
    report = json.loads((folder / "check.out").read_bytes())
    require(report["rules"] == RULE, "missing explicit rules identity")
    return row


def frozen_sdk(base, archived=False):
    import hashlib
    for name, digest in {
        "core-spec": "7f058d2995fec77e742cabb19f4499b5176dc6782ec4f77ce2bf15dd8af65004",
        "core-contracts": "ddaf230ddf7be20ad05395f0a8b62b86a50fa9cd9011c6c3ff14511322d66d31",
    }.items():
        key = Path("crates") / name / "Cargo.toml"
        raw = (base / key).read_bytes()
        require(raw == (pkg.ROOT / key).read_bytes() and
                hashlib.sha256(raw.replace(b'1.0.0"', b'0.5.0"')).hexdigest() == digest, name)
        if archived:
            (base / key).write_bytes(sdk_08(raw))
    raw = (pkg.HERE / "pkg-config.patch").read_bytes()
    require(hashlib.sha256(raw.replace(b'0.8.0"', b'0.5.0"')).hexdigest() ==
            "09ed056a7463c5646e1ce738310d9ab8c483c44716bb67cd4052a6d25196ba3c", "patch drift")
    (base / "pkg-config.patch").write_bytes(raw if archived else raw.replace(b'0.8.0"', b'1.0.0"'))


def package(base, env, folder, archive, archived=False):
    """Apply the existing public four-root patch against the current SDK."""
    folder.mkdir()
    app = pkg.unpack(archive, pkg.ARCHIVE, pkg.SHA, base)
    require(json.loads((app / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"] == pkg.REV,
            "pkg-config upstream revision")
    source = Path("src/lib.rs")
    before = m0.inputs(app)
    names = tuple(x.decode() for x in re.findall(rb"^pub fn (\w+)\(", before[source], re.M))
    require(names == pkg.ROOTS, "pkg-config selection")
    meta = dict(lib="pkg_config", integration=[])
    tests = m0.native(app, env, folder, "native", meta)
    require(m0.inputs(app) == before, "pkg-config native input drift")
    m0.execute(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--unidiff-zero",
                base / "pkg-config.patch"], app, env, folder / "patch")
    marked = m0.inputs(app)
    require({k for k in before.keys() | marked.keys() if before.get(k) != marked.get(k)}
            == {source, Path("Cargo.toml"), Path("Cargo.lock")}
            and marked[source].count(pkg.ATTR) == 4
            and marked[source].replace(pkg.ATTR, b"") == before[source], "pkg-config source drift")
    version = b"0.8.0" if archived else b"1.0.0"
    require(b'version = "=' + version + b'"' in marked[Path("Cargo.toml")], "pkg-config SDK")
    require(m0.native(app, env, folder, "marked", meta) == tests and m0.inputs(app) == marked,
            "pkg-config annotated tests")
    return app, {"pkg_config::" + s for s in names}, tests, marked


def position(marked, span):
    if not span:
        return ""
    path, start = span["file"], span["start"]
    data = marked[Path(path)]
    require(0 <= start <= span["end"] <= len(data), "invalid diagnostic span")
    prefix = data[:start].replace(pkg.ATTR, b"")
    return "{}:{}:{}".format(path, 1 + prefix.count(b"\n"), len(prefix) - prefix.rfind(b"\n"))


def expected_for_rule(frozen, stage, marked):
    """Derive only documented U-to-U refinements from original bytes.

    Never read a check result here. The archived CSV and the execution
    projection are kept separate. All other fields, including paths, stay exact.
    """
    expected = dict(frozen)
    reason, at = "first_" + stage, "at_" + stage
    if frozen["evidence_" + stage] != "unknown" or frozen[reason] not in {
            "UNSUPPORTED_EXPRESSION", "ARRAY_ELEMENT", "UNSUPPORTED_SLICE"}:
        return expected
    path, line, col = frozen[at].rsplit(":", 2)
    lines = marked[Path(path)].replace(pkg.ATTR, b"").splitlines()
    src = lines[int(line) - 1]
    start = int(col) - 1
    # The v0.8 while-let consumer checks the cursor on the full loop.
    if (frozen[reason] == "UNSUPPORTED_EXPRESSION" and start >= 6
            and re.match(rb"while let Some\(&\w+\) = \w+\.get\(\w+\) \{", src[start-6:])):
        expected[reason] = "READONLY_CURSOR"
        expected[at] = f"{path}:{line}:{int(col)-6}"
    # For nested repeats v0.8 checks the outer length before the inner item.
    elif frozen[reason] == "ARRAY_ELEMENT" and re.match(
            rb"\[\[\d+; [A-Za-z_]\w*\]; [A-Za-z_]\w*\]", src[start:]):
        expected[reason] = "FIXED_LENGTH"
    elif frozen[reason] == "UNSUPPORTED_SLICE" and re.match(
            rb"\[\[u\d+; [A-Za-z_]\w*\]; [A-Za-z_]\w*\]", src[start:]):
        expected[reason] = "MATRIX_LAYOUT"
    elif frozen[reason] == "UNSUPPORTED_SLICE" and src[start:].startswith(b"&[bool]"):
        # The released rule admits the boolean input. Identify the first
        # unsupported operation by its spelling in the pinned original body.
        operations = ((rb"std::collections::\w+::new\(\)", "UNRESOLVED_CALL"),
                      (rb"vec!\[false; \w+\]", "VECTOR_CAPACITY"))
        end = lines.index(b"}", int(line))
        sites = [(n, m.start()+1, cause) for n, row in enumerate(lines[int(line):end], int(line)+1)
                 for pattern, cause in operations if (m := re.search(pattern, row))]
        require(len(sites) == 1, "ambiguous operation after slice input")
        n, column, expected[reason] = sites[0]
        expected[at] = f"{path}:{n}:{column}"
    return expected


def compare(doc, marked, expected, totals, native, differences=None):
    """Compare each public symbol and the frozen first-cause projection in wire order."""
    roots, c = doc["roots"], doc["coverage"]
    rc = 1 if c["F"] else 2 if c["U"] else 0
    require(doc["rules"] == RULE and doc["waived"] is False and doc["strict_exit_code"] == rc
            and doc["status"] == doc["workspace_status"] == ("PASS", "REJECT", "UNKNOWN")[rc],
            "strict receipt")
    require(set(roots) == set(expected) and native == int(totals["native"])
            and all(c[k] == int(totals[k]) for k in "R V F T U support skipped generated".split()),
            "M4.1 inventory or native test drift")
    issues = [x for x in doc["diagnostics"] if x["severity"] != "warning"]
    require(all(x["symbol"] in roots for x in issues), "unattributed issue")
    for key, root in roots.items():
        want = expected_for_rule(expected[key], "m41", marked)
        require(root["declared"] == dict(no_panic=True, no_alloc=False, must_consume=[], pending_l2=[])
                and root["id"] == key, f"{key}: declaration")
        ev = root["evidence"]
        got = dict(evidence=ev, code="PASS", first="-", secondary="", at="", path="")
        ds = [x for x in issues if x["symbol"] == key]
        if ev == "verified":
            require(not ds, f"{key}: diagnostics on verified root")
        else:
            severity = {"violation": "error", "unknown": "unknown"}[ev]
            d = next((x for x in ds if x["severity"] == severity), None)
            require(d is not None, f"{key}: missing primary diagnostic")
            separator = " " if "symbol" in want else "|"
            got.update(code=d["code"], first=d["reason"], at=position(marked, d["span"]),
                       path="|".join(d["path"]),
                       secondary=separator.join(x["reason"] for x in ds if x is not d))
        if "symbol" in want:
            got.update(calls="|".join(root["calls"]), unresolved="|".join(root["unresolved"]))
        for field, value in got.items():
            if value != want[field + "_m41"]:
                require(differences is not None and field in ("first", "at", "secondary", "path"),
                        f"{key}: M4.1 {field} drift")
                differences.append(dict(symbol=key, field=field, old=want[field + "_m41"], observed=value))


def lookups(app, env, folder, doc):
    # A lookup can be FOUND while the workspace is still UNKNOWN.
    roots = doc["roots"]
    require(roots[GET]["calls"] == [CAST] and not roots[GET]["unresolved"]
            and roots[GET]["opaque"] is False and roots[GET]["evidence"] == "verified"
            and roots[CAST]["evidence"] == "verified" and roots[CURVE]["evidence"] == "unknown",
            "enum constructor or independent UNKNOWN drift")
    for command, key in (("query", GET), ("impact", GET), ("impact", CAST)):
        args = ["cargo", "core", command, key, "--snapshot", doc["snapshot"], "--rules", RULE,
                "--schema", SCHEMA, "--json"]
        out = json.loads(m0.execute(args, app, env, folder / (command + "-" + key.split("::")[-1])))
        require(out["command"] == command and out["schema"] == SCHEMA and out["rules"] == RULE
                and out["strict_exit_code"] == out["effective_exit_code"] == 0
                and out["snapshot"] == doc["snapshot"] and out["status"] == "FOUND"
                and out["roots"] == roots and out["workspace_status"] == "UNKNOWN", command)
        result = out["result"]
        require(result["id"] == key, "lookup id")
        if command == "query":
            require(result == roots[key], "query evidence")
        else:
            callers = [CURVE] if key == GET else [CURVE, GET]
            affected = sorted([key, *callers])
            require(result["direct"] == callers and result["dependent_roots"] == affected
                    and result["recheck"] == affected
                    and result["roots"] == {s: roots[s] for s in affected}, "reverse edges")


def revisions(app, env, folder, doc):
    # Preserve the same SDK path and every marked source byte in the first revision.
    repo = app.parent / "demo"
    work = repo / "app"
    shutil.copytree(app, work)
    shutil.copytree(app.parent / "crates", repo / "crates")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
             "-c", "gc.auto=0", "-c", "maintenance.auto=false",
             "-c", "user.email=fixture@example.invalid", *args],
            cwd=repo, env=env, text=True, timeout=30).strip()

    git("init", "-q")
    git("add", "-f", "app", "crates")
    git("commit", "-qm", "marked public archive")
    base = git("rev-parse", "HEAD")
    with (work / "src/lib.rs").open("ab") as f:
        f.write(b"\n// comment only\n")
    git("commit", "-qam", "comment only")
    head = git("rev-parse", "HEAD")
    require(git("diff", "--name-only", base, head) == "app/src/lib.rs", "Git inputs")
    before = files(repo)
    args = ["cargo", "core", "diff", "--base", base, "--head", head, "--rules", RULE, "--json"]
    diff = json.loads(m0.execute(args, work, env, folder / "diff", (2,)))
    assert_unchanged(before, files(repo), int((folder / "diff.rc").read_text()))
    require(diff["schema"] == "core.diff.v1" and diff["rules"] == RULE
            and diff["status"] == "INCOMPARABLE" and diff["exit_code"] == 2
            and diff["includes_uncommitted"] is False and diff["graph_complete"] is False
            and diff["incomplete"] == ["INCOMPLETE_EVIDENCE", "INCOMPLETE_GRAPH"],
            "incomplete Git view must stay explicit")
    for side, commit in (("base", base), ("head", head)):
        meta = diff[side]
        require(meta["commit"] == commit and meta["tools"]["rules"] == RULE
                and meta["coverage"] == doc["coverage"] and meta["graph_complete"] is False
                and meta["diagnostics"] == [dict(symbol=CURVE, code="UNKNOWN",
                                                  reason="UNSUPPORTED_EXPRESSION", path=[CURVE])],
                f"{side}: independent UNKNOWN")
    callers = {CAST: [CURVE, GET], GET: [CURVE], CURVE: []}
    require(len(diff["records"]) == 3 and {r["before"]["symbol"] for r in diff["records"]}
            == set(callers), "Git root inventory")
    for row in diff["records"]:
        key = row["before"]["symbol"]
        require(row["match"] == "exact" and all(row[k] == [] for k in ("review", "regressions", "additions")),
                f"{key}: spurious change")
        for revision, side in (("before", "base"), ("after", "head")):
            item = row[revision]
            require(item["symbol"] == key and item["evidence"] == doc["roots"][key]["evidence"]
                    and item["behavior"]["executed"] is False, f"{side}: Git proof")
            require([(x["symbol"], x[side]) for x in row["impact"]]
                    == [(s, [s, key]) for s in callers[key]], f"{side}: Git witness")
    print("get_t_for_x: verified, opaque=false, direct de_casteljau edge; query/impact agree; "
          "comment-only Git diff: no regression, INCOMPARABLE (bezier UNKNOWN, incomplete graph)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--archives", type=Path, required=True, action="append")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    identity = sha(binary)
    for name, digest in PINS.items():
        require(sha(DOC / name) == digest, f"{name}: baseline changed")
    catalog = json.loads((DOC / "pilots.json").read_bytes())
    policy = dict(catalog["policy"], rules=RULE)
    packages = archives(args.archives, catalog["projects"])
    totals = {r["archive"]: r for r in table("projects")}
    extension, old = table("roots"), table("pkg")
    require(set(totals) == set(packages) and len(extension) == 93 and len(old) == 4, "cohort")
    counts = Counter()
    with tempfile.TemporaryDirectory(prefix="public-") as tmp:
        base = Path(tmp).resolve()
        env = {k: v for k, v in m0.prepare(base, binary).items() if not k.startswith("GIT_")}
        frozen_sdk(base)
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
        for name, total in totals.items():
            folder = base / ("logs-" + name)
            print(name, flush=True)
            if name == pkg.ARCHIVE:
                expected = {r["symbol"]: r for r in old}
                inputs = package(base, env, folder, packages[name])
            else:
                expected = {r["id"]: r for r in extension if r["project"] == name}
                inputs = project(base, env, folder, packages[name], name,
                                    catalog["projects"][name], policy)
            app, roots, tests, marked = inputs
            row = evidence(app, env, folder, roots, policy)
            doc = json.loads((folder / "check.out").read_bytes())
            compare(doc, marked, expected, total, tests["native"])
            if name == BEZIER:
                lookups(app, env, folder, doc)
                revisions(app, env, folder, doc)
            require(m0.inputs(app) == marked, f"{name}: modified input")
            counts.update(row["roots"].values())
            print(" ".join(f"{k}={row['coverage'][k]}" for k in ("R", "V", "F", "U")), flush=True)
    require(sha(binary) == identity and counts == dict(verified=34, violation=8, unknown=55),
            "candidate or verdict totals changed")
    print("v0.8: 97 public roots match M4.1 (93 extension + 4 pkg-config), "
          "34 verified / 8 violations / 55 unknown")


if __name__ == "__main__":
    main()
