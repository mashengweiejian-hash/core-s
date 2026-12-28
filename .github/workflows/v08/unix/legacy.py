"""Run the five approved Unix history suites in order, with one locked CLI.

Use a fresh output directory and run from the frozen source root. The old
comparator, per-version digests and replay judge are immutable. The v0.6
520-row comparison is a separate phase with its own output directory.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
ROOT = Path.cwd().resolve()
VERSIONS = {"v0.1": 448, "v0.2": 520, "v0.3": 520, "v0.4": 520, "v0.5": 520}
TARGETS = {"darwin": "aarch64-apple-darwin", "linux": "x86_64-unknown-linux-gnu"}
# 95da66d:scripts/m4/history.json and 0c98c39:.rc05/{identity,v05}.json,
# respectively. The original status in the proposal file is preserved.
# Authorization is by exact digest from the accepted v0.5 and M5 records.
PINS = {
    "rows-v03.json": "309aafbd10ddad4e772089e7558ec075a41ae19cda09e9bcda546f9be5768132",
    "delta-v04.json": "36de314c9ebbe1b56e54cf973daa2327976e5aeb56def138728dc621e818b08b",
    "allow-v05.json": "452494c945781f7c495ade112f9a21b17668b992681facd1772b82535733e973",
}
# history_rows.py is the exact 95da66d:scripts/m4/compare.py, including
# platform-specific projection, token assignment and record ordering.
SOURCE = {
    "docs/v0.6/history.json": "79a63a5e853371223b23224fc169f69c38d09d2fbd2ce972f72f208f5e55bbd9",
    "scripts/v06/history_rows.py": "77cfa50b22b8f95269b9da64a10653ce335a782c257668cf81c40e4e0ad8a109",
    "scripts/v04/history_expect.py": "0419393dada11faf92207b38b1ac280e9ec07f9ec0c66482ed6aa2466cf2ecea",
    "scripts/v04/history_replay.py": "f0f76651dbf1a149a57e482b00827d28bf041a6a436815c933fe3e58ef728029",
    "scripts/v04/transfer.py": "ddfde691f59ea7bbe0af48cceb86516afcc78e25c4244976136ffd7f2ce0ad2d",
    "scripts/v04/history_identity.py": "feada649ec9a688a73efec1f9f79d403c03b3ee17a3bf07fd6eeacc0179a8318",
    "scripts/v06/history_verify.py": "937baf6963458bd52c402b60797abe317545dc27d85617327ed36ccdf764b671",
    "scripts/v06/history_scan.py": "52e5a6db2bf2af115403891b32c492cfe6f2bd67dcc99ee335963d0ab023e3e8",
    "scripts/regress.py": "f10313594056aa3c6e68d156a158569b9407f9a31b9e2d2f48ce6dd408f72aa9",
    "scripts/regression/inputs.sha256": "3cc47638528666b361c1202349dbae3d8642aeb5178294898b8f932e7305c230",
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def save(path, obj):
    with path.open("xb") as f:
        f.write(encode(obj))


def check_pins(binary, identity):
    assert sha(binary) == identity
    for name, want in PINS.items():
        assert sha(HERE / name) == want, name
    for name, want in SOURCE.items():
        assert sha(ROOT / name) == want, name
    # The v0.6.0 release only advanced two fixture version strings.
    # history_replay imports sha() alone. Authenticate both complete files.
    body = (ROOT / "scripts/v04/transfer.py").read_bytes()
    assert body.count(b"0.7.0") == 2
    body = body.replace(b"0.7.0", b"0.6.0")
    assert hashlib.sha256(body).hexdigest() == "97f6b14a22772b64e006b8445ea90a56266caa865784c1dcf39e5aed1269c8c0"
    assert body.count(b"0.6.0") == 2
    original = body.replace(b"0.6.0", b"0.5.0")
    assert hashlib.sha256(original).hexdigest() == "5eb0b668a1869ff34f3f32a0f7ae0a43827903fac0408b5e20a811586315dcd1"
    registry = read(ROOT / "docs/v0.6/history.json")
    for name, want in registry["files"].items():
        assert sha(ROOT / name) == want, name
    assert registry["approved_v05_sha256"] == PINS["allow-v05.json"]
    return registry


def expectations(registry):
    import history_rows as compare
    approved = read(HERE / "allow-v05.json")
    assert approved["rule"] == "v0.5" and approved["count"] == 520
    assert approved["candidate"] == "4cc6fde71859bfe06a230f3931ac2abff4f44368"
    archive = read(HERE / "rows-v03.json")
    patches = read(HERE / "delta-v04.json")
    tables = {}
    for host, projection in (("darwin", "rows"), ("linux", "portable")):
        old = archive[projection]
        cases = {v: {key: digest for digest, key in old[v]} for v in old}
        assert set(cases) == {"v0.1", "v0.2", "v0.3"}
        assert all(len(rows) == VERSIONS[v] == len(old[v]) for v, rows in cases.items())
        patch = patches[host]["expected"]
        assert len(patch) == 7 and all(cases["v0.3"][k] != d for k, d in patch.items())
        cases["v0.4"] = cases["v0.3"] | patch
        final = approved["platforms"][host]
        assert cases["v0.4"] == final["v04"]
        assert final["v04"].keys() == final["v05"].keys()
        changed = {k for k in final["v04"] if final["v04"][k] != final["v05"][k]}
        assert len(changed) == 45 and changed == approved["reasons"].keys()
        assert changed.isdisjoint({"boundaries/13-block-wide late use", "controls/57-cfg-cleanup.rs"})
        cases["v0.5"] = final["v05"]
        assert compare.tag(cases["v0.5"]) == registry["approved_v05"][host]
        assert {k: v[host][0] for k, v in registry["cases"].items()} == cases["v0.5"]
        assert {v: len(rows) for v, rows in cases.items()} == VERSIONS
        tables[host] = cases
    return tables[sys.platform], approved


def collect(binary, version, work):
    """Same driver as the v0.5 signed run. Only the unpacked v0.5
    boundary probe expects VECTOR_ALLOCATION for the one old macro."""
    import regress
    original = regress.unpack

    def unpack(path):
        order = original(path)
        file = path / "tests/boundaries.py"
        before = file.read_bytes()
        marker = b'trial("unmodeled macro", 2, "UNSUPPORTED_EXPRESSION"'
        assert before.count(marker) == 1
        file.write_bytes(before.replace(marker, b'trial("unmodeled macro", 1, "VECTOR_ALLOCATION"'))
        return order

    if version == "v0.5":
        regress.unpack = unpack
    args = SimpleNamespace(binary=binary, save=work / version, rules=version, part="all")
    with tempfile.TemporaryDirectory(prefix="legacy-") as folder:
        root = Path(folder).resolve(strict=True)
        try:
            regress.run(root, args)
        except BaseException:
            if (root / "out").is_dir():
                shutil.copytree(root / "out", work / "failed")
            raise


def run_one(binary, identity, work, version, oracle, approved):
    import history_rows as compare
    from history_expect import projection
    from history_identity import check_links, identities, materials
    from history_replay import check_replay

    check_pins(binary, identity)
    work.mkdir(mode=0o700)
    start = time.monotonic()
    name = "scripts/regression/projects.json"
    target = work / "source" / name
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / name, target)
    assert sha(target) == "cd3172adfb7d245a728b571a094faf422bc1ea95db09aacf395160b2fc0a3848"
    save(work / "baseline.json", {"files": {name: sha(target)}})
    bindings = materials(work)
    ids = {v: identities(bindings, v) for v in VERSIONS if v != "v0.5"}
    ids["v0.5"] = approved["identities"]["v0.5"]
    assert ids == approved["identities"] and len({x for r in ids.values() for x in r.values()}) == 15
    changed = set(approved["reasons"]) if version == "v0.5" else set()
    save(work / "expected.json", dict(rows=oracle, identities=ids, registered=sorted(changed)))
    print("START", version, len(oracle), flush=True)
    with (work / (version + ".log")).open("xb") as log:
        subprocess.run([sys.executable, "-Bu", Path(__file__).resolve(), "_collect",
                        binary, identity, version, work], check=True, stdout=log, stderr=subprocess.STDOUT)
    check_pins(binary, identity)
    raw = work / version
    if version in ("v0.4", "v0.5"):
        links = check_links(raw, ids[version])
        assert len(links) == 3
        save(work / "links.json", links)
    ordinary, extra = compare.load(work, version, identity)
    assert not ordinary.keys() & extra.keys()
    actual = ordinary | extra
    assert actual.keys() == oracle.keys() and len(actual) == VERSIONS[version]
    compared = {}
    with (work / "ledger.jsonl").open("xb") as ledger:
        for key, obj in actual.items():
            digest = compare.tag(projection(compare, obj))
            row = dict(key=key, rule=version, aux=key in extra, expected_v=oracle[key],
                       compared=digest, match=digest == oracle[key], registered=key in changed)
            ledger.write(encode(row))
            assert row["match"], (version, key)
            compared[key] = digest
    assert compared == oracle
    count = 0
    if version == "v0.4":
        replay = work / "replays.jsonl"
        check_replay(work, binary, raw, links, replay)
        rows = [json.loads(line) for line in replay.read_bytes().splitlines()]
        assert len(rows) == 21 and Counter(r["symbol"] for r in rows) == {name: 7 for name in links}
        count = len(rows)
    check_pins(binary, identity)
    result = dict(rule=version, binary=identity, platform=sys.platform, rows=len(compared),
                  digest=compare.tag(compared), registered=len(changed), replays=count,
                  seconds=round(time.monotonic() - start, 3))
    save(work / "complete.json", result)
    print("PASS", version, result["rows"], "replays", count, "seconds", result["seconds"], flush=True)
    return result


def main():
    if not __debug__ or sys.platform not in TARGETS:
        raise RuntimeError("native Unix host with Python assertions required")
    os.umask(0o077)
    os.environ.update(CARGO_NET_OFFLINE="true", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    os.environ.pop("CARGO_TARGET_DIR", None)
    sys.path[:0] = [str(ROOT / "scripts" / sub) for sub in ("v04", "v06", "")]
    if sys.argv[1:2] == ["_collect"]:
        _, binary, identity, version, work = sys.argv[1:]
        assert version in VERSIONS
        check_pins(Path(binary), identity)
        collect(Path(binary), version, Path(work))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--version", choices=VERSIONS)
    a = parser.parse_args()
    binary = a.binary.resolve(strict=True)
    out = a.out.resolve()
    if not out.exists():
        out.mkdir(mode=0o700, parents=True)
    assert out.is_dir() and not any(out.iterdir())
    registry = check_pins(binary, a.sha256)
    compiler = subprocess.check_output(["rustc", "-vV"], text=True)
    assert "host: " + TARGETS[sys.platform] in compiler.splitlines()
    tables, approved = expectations(registry)
    versions = [a.version] if a.version else list(VERSIONS)
    save(out / "start.json", dict(binary=a.sha256, platform=sys.platform, rustc=compiler,
                                  pins=PINS, source=SOURCE, versions=versions))
    try:
        results = [run_one(binary, a.sha256, out / ("g2-" + v), v, tables[v], approved) for v in versions]
        rows = sum(r["rows"] for r in results)
        replays = sum(r["replays"] for r in results)
        assert rows == sum(VERSIONS[v] for v in versions)
        assert replays == (21 if "v0.4" in versions else 0)
        if not a.version:
            assert rows == 2528 and replays == 21 and sum(r["registered"] for r in results) == 45
        save(out / "complete.json", dict(binary=a.sha256, platform=sys.platform, rows=rows,
                                         replays=replays, versions=results))
        print("PASS Unix legacy", rows, "replays", replays, flush=True)
    except BaseException as error:
        save(out / "HOLD.json", dict(binary=a.sha256, platform=sys.platform, failure=type(error).__name__))
        raise


if __name__ == "__main__":
    main()
