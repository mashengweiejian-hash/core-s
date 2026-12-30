"""G5 public cohort. Keep the independent v0.6 reference checks and platform split.

Based on 353ebe7's public97.py. Use only repository-local replay helpers,
pinned input tables, and fresh scratch space. No legacy checkout required.
"""
from collections import Counter
import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

if not __debug__ or sys.version_info < (3, 12):
    raise SystemExit("Python 3.12+ with assertions required")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/v06"))
import reproduce as replay

m0 = replay.m0
require, sha = replay.require, replay.sha
PKG = replay.pkg.ARCHIVE
P3 = "pkg_config::target_supported"
HOST = sys.platform
CFG_TESTS = {
    "darwin": ["tests::system_library_mac_test"],
    "linux": ["tests::system_library_linux_test"],
    "win32": [],
}
# Upstream pkg-config 0.3.34 src/lib.rs:1129-1225. Both the original and the
# marked build must run the exact applicable test set. The CSV is from macOS.
PKG_TESTS = sorted(CFG_TESTS[HOST] + [
    "tests::link_filename_apple", "tests::link_filename_linux",
    "tests::link_filename_mingw", "tests::link_filename_msvc",
])
STRICT_EXCLUSIONS = {
    "graph_coloring_rs::backtrack::chromatic_number_backtrack",
    "graph_coloring_rs::chromatic::chromatic_upper_bound",
}
PINS = {**replay.PINS,
    "tables/m5-roots.csv": "b7d12506383509b020209e1e62cca88edd55df0d214e8465761eae1250901c67",
}


def save(path, data):
    with path.open("xb") as dest:
        dest.write((json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())


def platform_expectations(totals, expected, m5):
    # PLAN §2 and M5.md:40 scope the confirmed panic to Unix. The paths are
    # unchanged: environment.rs:116 flags NonUnicode as approximate on Windows.
    # walk.rs:222,259-273 downgrades the first stop and deduplicates its site.
    if HOST != "win32":
        return
    require((totals[PKG]["F"], totals[PKG]["U"]) == ("1", "3"), "Unix reference totals")
    totals[PKG] = dict(totals[PKG], F="0", U="4")
    for table, release in ((expected[PKG], "m41"), (m5, "m5")):
        row = table[P3]
        fields = ("evidence", "code", "first", "secondary")
        require(tuple(row[field + "_" + release] for field in fields) ==
                ("violation", "PANIC", "EXPLICIT_PANIC",
                 "UNPROVEN_REACHABILITY MACRO_BINDING UNSUPPORTED_EXPRESSION TAIL_TEMPORARY"),
                "Unix P3 reference")
        values = ("unknown", "UNKNOWN", "UNPROVEN_REACHABILITY",
                  "MACRO_BINDING UNSUPPORTED_EXPRESSION TAIL_TEMPORARY")
        table[P3] = {**row, **{field + "_" + release: value
                               for field, value in zip(fields, values, strict=True)}}
    # M5 includes the previous reference columns as well.
    m5[P3] = dict(m5[P3], evidence_m41="unknown", first_m41="UNPROVEN_REACHABILITY")


def check_p3(doc, marked):
    """Check the entire ordered issue set, original source slices and witnesses."""
    source = marked[Path("src/lib.rs")]
    original = source.replace(replay.pkg.ATTR, b"")
    require(hashlib.sha256(original).hexdigest() ==
            "30aa8db7d5e696f19306731710161afa595bc6b22f76a014e40fbf1dac715b81",
            "P3 original library identity")
    calls = [P3, "pkg_config::Config::target_supported", "pkg_config::Config::targeted_env_var"]
    reads = ["std::env::var_os(TARGET)=NonUnicode(1)", "std::env::var_os(HOST)=Unicode(1)",
             "if@638=false"]
    first = "std::env::var(TARGET)=NonUnicode(1)"
    second = "std::env::var(HOST)=Unicode(1)"
    end = ["match@664 arm 2", "panic! standard formatting"]
    panic = (25634, 25767, "674:17", b'panic!(\n                    "HOST or TARGET environment '
             b'variable is not valid unicode: {:?}",\n                    s\n                )')
    issues = []

    def issue(reason, point, path):
        start, stop, at, snippet = point
        span = dict(file="src/lib.rs", start=start, end=stop)
        require(source[start:stop] == snippet and replay.position(marked, span) == "src/lib.rs:" + at,
                "P3 source anchor " + at)
        violation = reason == "EXPLICIT_PANIC"
        issues.append(dict(symbol=P3, code="PANIC" if violation else "UNKNOWN", reason=reason,
                           severity="error" if violation else "unknown", span=span, path=path,
                           level="L1", source="core", message=reason, secondary=[], public_root=True,
                           evidence="static_path" if violation else "incomplete"))

    if HOST == "win32":
        issue("UNPROVEN_REACHABILITY", panic, calls + reads + [first, second] + end)
    else:
        issue("EXPLICIT_PANIC", panic, calls + reads + [first, second] + end)
        issue("UNPROVEN_REACHABILITY", panic, calls + reads +
              [first, "std::env::var(HOST)=NonUnicode(2)"] + end)
    issue("MACRO_BINDING", (25901, 25948, "684:13", b'println!("cargo:rerun-if-env-changed={}", name)'),
          calls + ["pkg_config::Config::env_var_os"] + reads +
          [first, "std::env::var(HOST)=Absent", "match@664 arm 1", "if@687=true"])
    issue("UNSUPPORTED_EXPRESSION", (25033, 25057, "663:32", b"""target.replace('-', "_")"""),
          calls + reads + ["std::env::var(TARGET)=Empty", second, "match@664 arm 0", "if@666=false"])
    issue("TAIL_TEMPORARY", (17695, 17727, "462:5", b'Config::new().target_supported()'),
          [P3, reads[0], "std::env::var_os(HOST)=NonUnicode(1)", "if@638=true", "return@639 normal"])
    observed = [d for d in doc["diagnostics"] if d["symbol"] == P3]
    require(len(observed) == len(issues), "P3 diagnostic inventory")
    for actual, want in zip(observed, issues, strict=True):
        require({k: actual[k] for k in want} == want, "P3 diagnostic " + want["reason"])


def native_total(folder, name, total, tests):
    if name != PKG:
        return total
    require(total["native"] == "5" and tests == {"native": len(PKG_TESTS)}, "pkg-config cfg count")
    for stage in ("native", "marked"):
        output = (folder / (stage + "-test.out")).read_bytes()
        names = re.findall(rb"^test (tests::\w+) \.\.\. ok\r?$", output, re.M)
        require(sorted(t.decode("ascii") for t in names) == PKG_TESTS,
                f"{stage} pkg-config test identity")
    return dict(total, native=str(len(PKG_TESTS))) if HOST == "win32" else total


def portable(doc, marked):
    # The only wire change in this COPY is the Windows separator inside
    # span.file. Raw check.out and the query/impact/diff checks remain native.
    result = copy.deepcopy(doc)
    if HOST == "win32":
        for entry in [*result["diagnostics"], *result["roots"].values()]:
            span = entry.get("span")
            if span:
                original = span["file"]
                path = Path(original)
                converted = original.replace("\\", "/")
                require(path in marked and converted == path.as_posix()
                        and Path(converted) == path, "invalid relative span file")
                span["file"] = converted
    return result


def project_view(doc, marked, expected, m5, name):
    """Observed G5 rows. Compare to the M5 table in addition to replay.compare."""
    roots = {}
    diagnostics = [d for d in doc["diagnostics"] if d["severity"] != "warning"]
    for key, root in doc["roots"].items():
        prior = expected[key]
        evidence = root["evidence"]
        fields = dict(evidence=evidence, code="PASS", first="-", secondary="", at="", path="")
        issues = [d for d in diagnostics if d["symbol"] == key]
        if evidence != "verified":
            severity = {"violation": "error", "unknown": "unknown"}[evidence]
            primary = next(d for d in issues if d["severity"] == severity)
            separator = " " if name == PKG else "|"
            fields.update(code=primary["code"], first=primary["reason"],
                          secondary=separator.join(d["reason"] for d in issues if d is not primary),
                          at=replay.position(marked, primary["span"]), path="|".join(primary["path"]))
        prior_unknown = prior["evidence_v05"] == "unknown"
        solved = int(prior_unknown and evidence in ("verified", "violation"))
        strict = int(solved and key not in STRICT_EXCLUSIONS)
        added = int(not prior_unknown and evidence == "unknown")
        reference = replay.expected_for_rule(m5[key], "m5", marked)
        require(all(reference[k] == prior[k] for k in ("group", "project", "id", "evidence_v05",
                "first_v05", "evidence_m41", "first_m41"))
                and all(reference[k + "_m5"] == v for k, v in fields.items()), f"{key}: M5 evidence")
        require((reference["S"], reference["strict"]) ==
                (("", "") if name == PKG else (str(solved), str(strict))), f"{key}: M5 scores")
        if name == PKG:
            solved = strict = added = None  # The four old roots have a separate gate.
        historical = {field: m5[key][field + "_m5"] for field in ("first", "at")}
        roots[key] = dict(**fields, historical=historical, id=prior["id"], evidence_v05=prior["evidence_v05"],
                          S=solved, strict=strict, A=added, calls=root["calls"],
                          unresolved=root["unresolved"], opaque=root["opaque"],
                          diagnostics=[{k: d[k] for k in ("code", "reason", "severity", "span", "path")}
                                       for d in issues])
    return dict(status=doc["status"], exit=doc["strict_exit_code"], coverage=doc["coverage"],
                roots=roots)


def score(projects):
    extension = [(name, key, v) for name, project in projects.items() if name != PKG
                 for key, v in project["roots"].items()]
    rows = [v for _, _, v in extension]
    counts = Counter(v["evidence"] for v in rows)
    u = sum(v["evidence_v05"] == "unknown" for v in rows)
    new = sum(v["S"] for v in rows)
    strict = sum(v["strict"] for v in rows)
    a = sum(v["A"] for v in rows)
    new_f = sum(v["S"] for v in rows if v["evidence"] == "violation")
    retained_f = sum(v["evidence"] == v["evidence_v05"] == "violation" for v in rows)
    sites = {(name, v["at"]) for name, _, v in extension if v["evidence"] == "unknown"}
    reasons = Counter(v["first"] for v in rows if v["evidence"] == "unknown")
    require(len(rows) == 93 and u == 92 and new - a >= 40 and strict - a >= 38 and a == 0
            and counts == dict(verified=34, violation=7, unknown=52)
            and new_f == 6 and retained_f == 1 and len(sites) == 44, "G5 extension")
    require({key for _, key, v in extension if v["S"] != v["strict"]} == STRICT_EXCLUSIONS,
            "G5 strict exclusions")
    changes = Counter((v["historical"]["first"], v["first"]) for v in rows
                      if any(v[k] != val for k, val in v["historical"].items()))
    require(changes == {("UNSUPPORTED_EXPRESSION", "READONLY_CURSOR"): 2,
                        ("ARRAY_ELEMENT", "FIXED_LENGTH"): 2,
                        ("UNSUPPORTED_SLICE", "MATRIX_LAYOUT"): 1,
                        ("UNSUPPORTED_SLICE", "UNRESOLVED_CALL"): 1,
                        ("UNSUPPORTED_SLICE", "VECTOR_CAPACITY"): 1}, "U migration inventory")
    pkg = {v["id"]: v["code"] for v in projects[PKG]["roots"].values()}
    require(pkg == {"P1": "UNKNOWN", "P2": "UNKNOWN",
                    "P3": "UNKNOWN" if HOST == "win32" else "PANIC", "P4": "UNKNOWN"},
            "G5 old public")
    counts.update(v["evidence"] for v in projects[PKG]["roots"].values())
    f, unknown = (7, 56) if HOST == "win32" else (8, 55)
    require(counts == dict(verified=34, violation=f, unknown=unknown), "public verdict totals")
    migrations = {key: dict(before=v["historical"], after={k: v[k] for k in ("first", "at")})
                  for _, key, v in extension if v["evidence"] == "unknown"
                  and any(v[k] != val for k, val in v["historical"].items())}
    require(len(migrations) == 7, "unaccounted U change")
    return dict(projects=len(projects), migrated_unknowns={b: n for (a, b), n in changes.items()},
                migrations=migrations,
                R=sum(counts.values()), V=counts["verified"],
                F=counts["violation"], U=counts["unknown"], T=0, pkg=pkg,
                extension=dict(R=len(rows), U05=u, S=new, strict=strict, A=a, net=new-a,
                               strict_net=strict-a, new_violations=new_f, retained_violations=retained_f,
                               unknown_sites=len(sites), unknown_by_reason=reasons))


def run(dest, cli, identity, catalog, archives, totals, expected, m5, *, archived, first=None):
    dest.mkdir()
    policy = dict(catalog["policy"], rules=replay.RULE)
    rows, projects, differences = {}, {}, []
    require(sha(cli) == identity, "candidate drift")
    with tempfile.TemporaryDirectory(prefix="p97-") as tmp:
        base = Path(tmp).resolve(strict=True)
        require(not any(base.iterdir()), "nonempty directory")
        env = {k: v for k, v in m0.prepare(base, cli).items() if not k.startswith("GIT_")}
        replay.frozen_sdk(base, archived=archived)
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
        for name, total in totals.items():
            print(dest.name, name, flush=True)
            folder = dest / name
            if name == PKG:
                inputs = replay.package(base, env, folder, archives[name], archived=archived)
            else:
                inputs = replay.project(base, env, folder, archives[name], name,
                                    catalog["projects"][name], policy, archived=archived)
            app, roots, tests, marked = inputs
            native = native_total(folder, name, total, tests)
            require(tests["native"] == int(native["native"]), f"{name}: native tests")
            if name == "easings-0.1.0":
                require(tests["separate_finiteness"] == 66, "separate finiteness observations")
            row = replay.evidence(app, env, folder, roots, policy)
            raw = json.loads((folder / "check.out").read_bytes())
            doc = portable(raw, marked)
            # Keep all strictly attributed diagnostic deltas from the official
            # run together. Unregistered deltas block the candidate comparison.
            start = len(differences)
            replay.compare(doc, marked, expected[name], native, tests["native"], differences)
            if len(differences) != start:
                for delta in differences[start:]:
                    check = json.dumps(delta, ensure_ascii=True)
                    require(not re.search(r"(?i)/(?:users|home|private|tmp|var)/|[a-z]:[\\/]|https?://", check),
                            "unexpected diagnostic path")
                    print("Public diagnostic mismatch", check, flush=True)
                require(m0.inputs(app) == marked and sha(cli) == identity, "inputs changed")
                continue
            if name == PKG:
                check_p3(doc, marked)
            require(not raw["pending_l2"] and not raw["waiver_reasons"], "pending L2 or waiver")
            rows[name] = {**row, **tests}
            projects[name] = project_view(doc, marked, expected[name], m5, name)
            save(folder / "observed.json", projects[name])
            if first is not None:
                require(rows[name] == first[0][name] and projects[name] == first[1][name],
                        f"{name}: second clean directory mismatch")
            if name == replay.BEZIER:
                replay.lookups(app, env, folder, raw)
                replay.revisions(app, env, folder, raw)
            require(m0.inputs(app) == marked and sha(cli) == identity, f"{name}: input or CLI drift")
    require(not differences, f"{len(differences)} unregistered diagnostic differences")
    save(dest / "rows.json", rows)
    save(dest / "projection.json", dict(rules=replay.RULE, schema=replay.SCHEMA,
                                        score=score(projects), projects=projects))
    return rows, projects


def common96_sha256(projection):
    # Keep all 97 rows and native aggregates in projection.json. Cross-host
    # compare the other 96 roots and every invariant P3/project field here.
    data = json.loads(projection)
    score = data["score"]
    for key in ("F", "U"):
        del score[key]
        del data["projects"][PKG]["coverage"][key]
    del score["pkg"]["P3"]
    package = data["projects"][PKG]
    del package["status"], package["exit"]
    p3 = package["roots"].pop(P3)
    # The historical projection also records the platform-specific first cause.
    require(p3["historical"] == {"first": p3["first"], "at": p3["at"]}, "P3 migration")
    del p3["historical"]
    data["p3_common"] = {k: v for k, v in p3.items()
                         if k not in ("code", "evidence", "first", "secondary", "diagnostics")}
    data["p3_common"]["secondary_diagnostics"] = p3["diagnostics"][-3:]
    require(sum(len(p["roots"]) for p in data["projects"].values()) == 96, "common cohort")
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def review(cli, catalog, archives, dest, *, archived=False):
    dest.mkdir(mode=0o700)
    identity = sha(cli)
    require(replay.DOC == ROOT / "docs/v0.6" and replay.RULE == "v0.8"
            and replay.SCHEMA == "core.agent.v3", "unexpected replay module")
    for filename, digest in PINS.items():
        require(sha(replay.DOC / filename) == digest, f"{filename}: baseline changed")
    totals = {v["archive"]: v for v in replay.table("projects")}
    extension, old = replay.table("roots"), replay.table("pkg")
    expected = {name: {r["id"]: r for r in extension if r["project"] == name} for name in totals}
    expected[PKG] = {r["symbol"]: r for r in old}
    with (replay.DOC / "tables/m5-roots.csv").open(encoding="utf-8", newline="") as f:
        m5 = {r["symbol"]: r for r in csv.DictReader(f)}
    require(len(totals) == 8 and set(totals) == set(archives) and len(extension) == 93
            and len(old) == 4 and len(m5) == 97 and set(m5) == set().union(*expected.values()),
            "public cohort")
    platform_expectations(totals, expected, m5)
    digests = {name: sha(path) for name, path in archives.items()}
    save(dest / "identity.json", dict(binary=identity, platform=HOST, archives=digests, archived_sdk=archived,
                                       pins=PINS, pkg_tests=PKG_TESTS))
    params = (cli, identity, catalog, archives, totals, expected, m5)
    first = run(dest / "primary", *params, archived=archived)
    run(dest / "second", *params, archived=archived, first=first)
    for filename in ("rows.json", "projection.json"):
        require((dest / "primary" / filename).read_bytes() == (dest / "second" / filename).read_bytes(),
                f"mismatched {filename}")
    require(sha(cli) == identity and all(sha(archives[k]) == v for k, v in digests.items())
            and all(sha(replay.DOC / k) == v for k, v in PINS.items()), "final identity")
    projection = (dest / "primary/projection.json").read_bytes()
    result = dict(platform=HOST, binary=identity, clean_directories=2, pkg_tests=PKG_TESTS,
                  native_per_stage_per_directory=sum(v["native"] for v in first[0].values()),
                  separate_finiteness_per_stage_per_directory=sum(v.get("separate_finiteness", 0)
                                                                   for v in first[0].values()),
                  projection_sha256=hashlib.sha256(projection).hexdigest(),
                  common96_sha256=common96_sha256(projection),
                  p3_domain="windows-unknown" if HOST == "win32" else "unix-byte-environment",
                  score=json.loads(projection)["score"])
    result["independent_projections"] = [
        sha(dest / source / "projection.json") for source in ("primary", "second")
    ]
    return result, projection
