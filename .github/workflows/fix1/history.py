"""One non-scoring, public Linux rule per runner. Frozen comparators run unmodified."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import fields

HERE = Path(__file__).resolve().parent
SOURCE = "3af6ff4741eceffb389be648d5f00c02cb866b01"
PINS = {
    "unix/legacy.py": "272944b71294ae3027ff5fcaa5e6756ea339ee75008f8bc7cb5fd5e3c02ac413",
    "unix/rows-v03.json": "309aafbd10ddad4e772089e7558ec075a41ae19cda09e9bcda546f9be5768132",
    "unix/delta-v04.json": "36de314c9ebbe1b56e54cf973daa2327976e5aeb56def138728dc621e818b08b",
    "unix/allow-v05.json": "452494c945781f7c495ade112f9a21b17668b992681facd1772b82535733e973",
    "common/diagnostics.py": "8f335729d2c3ee8489fc21e940ee8d2b117c55aed4ff3d9acc583ea52dc51c1e",
}


def extract(dest):
    dest.mkdir()
    for file, digest in PINS.items():
        data = subprocess.check_output(["git", "show", SOURCE + ":.github/workflows/v07/" + file])
        assert hashlib.sha256(data).hexdigest() == digest, file
        (dest / Path(file).name).write_bytes(data)
        print(file, digest)


def audit(version, folder, identity, expected, dest):
    import history_rows as judge
    from history_verify import stamp
    main, extra = judge.load(folder, version, identity)
    assert main.keys().isdisjoint(extra)
    rows = main | extra
    known = fields.references()
    suites = json.loads(Path("scripts/regression/l1.json").read_bytes())
    changes = []
    ledger = {}
    for key in sorted(rows.keys() | expected.keys()):
        if key not in expected:
            changes.append(dict(key=fields.fingerprint(key), field="$", actual="extra row"))
            continue
        if key not in rows:
            changes.append(dict(key=key, field="$", actual="missing row"))
            continue
        obj = judge.portable(rows[key])
        if version == "v0.6" and key.split("/")[0] in suites:
            for name in ("start", "end"):
                if obj[name] != "<time>":
                    stamp(obj[name])
                    obj[name] = "<time>"
        ledger[key] = judge.tag(obj)
        if ledger[key] != expected[key]:
            print("MISMATCH", version, key, "expected", expected[key], "actual", ledger[key])
            for diff in fields.differences(known[expected[key]], fields.public(obj)):
                changes.append(dict(key=key, **diff))
    (dest / "rows.json").write_text(json.dumps(ledger, sort_keys=True, indent=2))
    if changes:
        (dest / "differences.json").write_text(json.dumps(changes, indent=2))
        for change in changes:
            print("FIELD", version, json.dumps(change))
    return ledger


def main(version, binary):
    assert __debug__ and sys.platform == "linux" and os.environ["CARGO_NET_OFFLINE"] == "true"
    scratch = Path(os.environ["RUNNER_TEMP"]) / "isolated"
    extract(scratch)
    sys.path[:0] = list(map(str, [scratch, "scripts/v04", "scripts/v06", "scripts"]))
    import diagnostics
    import legacy
    import history_rows as judge
    diagnostics.public()
    assert legacy.sha(HERE / "fields.jsonl") == "b6e1ed63b09d4f72fab89fcdba4231050d083f7bfaf99e03bbce0da6d092e7b4"
    identity = legacy.sha(binary)
    registry = legacy.check_pins(binary, identity)
    tables, _ = legacy.expectations(registry)
    tables["v0.6"] = {k: row["linux"][1] for k, row in registry["cases"].items()}
    expected = tables[version]
    assert set(fields.references()) == {h for table in tables.values() for h in table.values()}
    dest = Path("receipts")
    dest.mkdir()
    out = scratch / "out"
    explicit = version == "v0.6"
    folder = out if explicit else out / ("g2-" + version)
    logs = []
    start = time.monotonic()

    def step(name, script, *args):
        log = scratch / (name + ".log")
        logs.append(log)
        print("START", version, name, identity, flush=True)
        with log.open("xb") as f:
            subprocess.run([sys.executable, "-Bu", script, "--binary", binary, *args],
                           check=True, stdout=f, stderr=subprocess.STDOUT)
        return log

    try:
        if explicit:
            scan = step("scan", "scripts/v06/history_scan.py", "--save", out)
            shutil.copyfile(scan, out / "v0.6.log")
            check = step("verify", "scripts/v06/history_verify.py", "--save", out)
            assert b"520/520, 3/3 replay bindings" in check.read_bytes()
            shutil.copyfile(check, dest / "verify.log")
            print(check.read_text())
        else:
            logs.append(folder / (version + ".log"))
            log = step("legacy", scratch / "legacy.py", "--sha256", identity,
                       "--out", out, "--version", version)
            print(log.read_text())
            receipt, = legacy.read(out / "complete.json")["versions"]
            assert receipt["replays"] == (21 if version == "v0.4" else 0)
            assert receipt["registered"] == (45 if version == "v0.5" else 0)
            assert receipt["digest"] == judge.tag(expected)
            shutil.copyfile(out / "complete.json", dest / "legacy.json")
            if version == "v0.4":
                shutil.copyfile(folder / "replays.jsonl", dest / "replays.jsonl")
    except BaseException:
        try:
            if (folder / version).is_dir():
                audit(version, folder, identity, expected, dest)
        finally:
            for log in logs:
                if log.is_file():
                    diagnostics.publish(log.stem, log.read_bytes())
        raise
    ledger = audit(version, folder, identity, expected, dest)
    assert ledger == expected and legacy.sha(binary) == identity
    result = dict(rule=version, rows=len(ledger), digest=judge.tag(ledger), binary=identity,
                  registered=receipt["registered"] if not explicit else
                  sum(item["linux"][0] != item["linux"][1] for item in registry["cases"].values()),
                  replays=0 if explicit else receipt["replays"], bindings=3 if explicit else 0,
                  unregistered=0, seconds=round(time.monotonic() - start, 3))
    print("PASS", result)
    result.update(product=os.environ["PRODUCT"], revision=os.environ["GITHUB_SHA"],
                  attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]), run=os.environ["GITHUB_RUN_ID"],
                  compiler=subprocess.check_output(["rustc", "-vV"], text=True))
    (dest / "summary.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]).resolve(strict=True))
