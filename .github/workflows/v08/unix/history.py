"""Frozen Unix history split. The only sample path is the approved native Mac path."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import legacy

ROOT = Path.cwd().resolve(strict=True)
sys.path[:0] = [str(ROOT / "scripts" / s) for s in ("v04", "v06", "")]
import history_identity as binding
import history_replay
import history_rows as judge
import history_scan
import history_verify
import regress
from legacy import encode, save, sha

V6 = history_scan.RULE
OLD = legacy.VERSIONS
RULES = [*OLD, V6]
PROJECTS = "scripts/regression/projects.json"
# These are four original public controls, with the original zero-based ordinals.
SAMPLE = {
    0: ("try-param-ok.rs", "PASS", 0),
    1: ("try-param-bad.rs", "REJECT", 1),
    56: ("alias.rs", "UNKNOWN", 2),
    59: ("forget.rs", "UNKNOWN", 2),
}


def oracle():
    here = Path(__file__).resolve().parent
    for name, expected in {
        **legacy.PINS,
        "legacy.py": "5eaa040c8c530b4a6baa01e101f3e45dcd014179beeaf40678fa9ccfa203bb1c",
        "p3.py": "70152d8709b84070b731ea26e2115cbeb26f628167a537769cd841292c4a4f1f",
    }.items():
        assert sha(here / name) == expected, name
    for name, expected in legacy.SOURCE.items():
        assert sha(ROOT / name) == expected, name
    ledger = history_verify.registration()
    tables, approved = legacy.expectations(ledger)
    tables[V6] = {k: v[sys.platform][1] for k, v in ledger["cases"].items()}
    inputs = legacy.read(ROOT / "scripts/regression/l1.json")
    ordered = ["history", "fresh-a", "fresh-b", "blind-a", "blind-b", "arithmetic", "controls"]
    assert len({r["source"] for g in ordered for r in inputs[g]}) == 172
    assert sum(len(inputs[g]) for g in ordered[:-1]) == 100
    for ix, (name, _, _) in SAMPLE.items():
        assert inputs["controls"][ix]["file"] == name
        assert all(f"controls/{ix:02}-{name}" in table for table in tables.values())
    return ledger, tables, approved


def diagnostic(output):
    """Never expose raw invocations, environment values, paths or Rust source."""
    if not output.is_file():
        return
    print("history transcript digest", sha(output), flush=True)
    for line in output.read_text(errors="replace").splitlines()[-48:]:
        frame = re.search(r'File "[^"]*/([a-z0-9_]+\.py)", line (\d+)', line)
        assert_fail = re.match(r"(?:[a-z_]+\.)?([A-Za-z]+(?:Error|Exit|Expired))[: ]", line)
        mismatch = re.match(r"MISMATCH ([\w.-]+\.rs) ([A-Z_]+) (-?\d+) ", line)
        if frame:
            print("history frame", *frame.groups(), flush=True)
        elif assert_fail:
            print("history failure", assert_fail[1], flush=True)
        elif mismatch:
            print("history mismatch", *mismatch.groups(), flush=True)
        elif line == "AssertionError":
            print("history assertion failed", flush=True)


def run(program, args, output, *, cwd, env):
    with output.open("xb") as log:
        result = subprocess.run([sys.executable, "-Bu", program, *args], cwd=cwd, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        print("history child failed", program.name, result.returncode, flush=True)
        diagnostic(output)
        raise RuntimeError("frozen history child failed")


def collect_mac(cli, identity, version, folder):
    """Keep the original prove driver, schema and oracle rows. Select by original index."""
    folder.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="hist-mac-") as tmp:
        work = Path(tmp).resolve(strict=True)
        regress.unpack(work)
        if version == V6:
            history_scan.adapt(work)
        for name in ("bin", ".cargo", "results", "tmp", "home"):
            (work / name).mkdir()
        binary = work / "bin/cargo-core"
        shutil.copy2(cli, binary)
        selected = work / "validation/controls/oracle.json"
        rows = legacy.read(selected)
        assert len(rows) == 72
        selected.write_bytes(encode([rows[ix] for ix in SAMPLE]))
        save(work / "results/seal.json", dict(sha256=identity, replay_order=["controls"]))
        subprocess.run(["cargo", "vendor", "--quiet", "--offline", "--locked", str(work / "vendor")],
                       cwd=ROOT, stdout=subprocess.DEVNULL, check=True)
        (work / ".cargo/config.toml").write_text(
            '[net]\noffline = true\n[source.crates-io]\nreplace-with = "vendored"\n'
            '[source.vendored]\ndirectory = "vendor"\n')
        env = dict(os.environ, TMPDIR=str(work / "tmp"), CORE_BIN=str(binary),
                   CORE_TEST_RULES=version, CARGO_HOME=str(work / "home"), PYTHONUNBUFFERED="1")
        groups = ["prove"]
        if version in ("v0.4", V6):
            groups.extend(["pilot", "portability"])
        for group in groups:
            assert sha(binary) == sha(cli) == identity
            run(work / "tests" / (group + ".py"), [folder], folder / (group + ".log"),
                cwd=work, env=env)
            assert sha(binary) == sha(cli) == identity
            if group != "prove":
                doc = legacy.read(folder / (group + ".json"))
                assert doc["sha256"] == identity and len(doc["runs"]) == (18 if group == "pilot" else 12)


def sample_rows(folder, identity):
    """Recover the fixed per-row projection of history_rows.load for these L1 controls."""
    snapshots = set()
    source = legacy.read(ROOT / "scripts/regression/l1.json")["controls"]
    raw = legacy.read(folder / "controls.json")
    assert len(raw) == len(SAMPLE)
    for (ix, (name, status, rc)), row in zip(SAMPLE.items(), raw, strict=True):
        key = f"controls/{ix:02}-{name}"
        assert row["case"] == name and row["ok"] is True and row["binary_sha256"] == identity, key
        assert row["input_sha256"] == hashlib.sha256(source[ix]["source"].encode()).hexdigest()
        assert row["exit"] == rc and row["response"]["status"] == status, key
        row["binary_sha256"] = "<cli>"
        for field in ("start", "end"):
            history_verify.stamp(row[field])
            row[field] = "<time>"
        # history_rows.load consumes exactly 100 distinct L1 sources before controls.
        # Reject a repeated snapshot. Never fit ordinals by searching expected digests.
        token = row["response"]["snapshot"]
        assert re.fullmatch("s_[0-9a-f]{64}", token) and token not in snapshots, key
        snapshots.add(token)
        row["response"]["snapshot"] = f"s@{100 + ix}"
        assert not re.search(r"(s|ce)_[0-9a-f]{64}", judge.canonical(row)), key
        if ix == 59:
            span = row["response"]["diagnostics"][0]["span"]
            assert span["start"] == 274 and span["end"] == (290 if folder.name == V6 else 293)
        yield key, row


def v04_setup(work, approved):
    target = work / "source" / PROJECTS
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / PROJECTS, target)
    assert sha(target) == "cd3172adfb7d245a728b571a094faf422bc1ea95db09aacf395160b2fc0a3848"
    save(work / "baseline.json", {"files": {PROJECTS: sha(target)}})
    ident = binding.identities(binding.materials(work), "v0.4")
    assert ident == approved["identities"]["v0.4"]
    return ident


def record(out, version, key, actual, expected, **extra):
    row = dict(rule=version, key=key, compared=actual, expected=expected,
               match=expected == actual, **extra)
    with (out / "ledger.jsonl").open("ab") as log:
        log.write(encode(row))
    assert row["match"], (version, key, expected, actual)


def execute(cli, identity, out, raw):
    ledger, tables, approved = oracle()
    legacy.check_pins(cli, identity)
    info = subprocess.check_output(["rustc", "-vV"], text=True)
    assert "host: " + legacy.TARGETS[sys.platform] in info.splitlines()
    sample = sys.platform == "darwin"
    versions = []
    for version in RULES:
        print("START history", sys.platform, version, flush=True)
        start = time.monotonic()
        work = raw / ("g2-" + version)
        folder = work / version
        want = tables[version]
        legacy.check_pins(cli, identity)
        if sample:
            work.mkdir(mode=0o700)
            collect_mac(cli, identity, version, folder)
            keys = set()
            for key, value in sample_rows(folder, identity):
                keys.add(key)
                detail = dict(status=value["response"]["status"], exit=value["exit"])
                if key == "controls/59-forget.rs":
                    pos = value["response"]["diagnostics"][0]["span"]
                    detail["bytes"] = [pos["start"], pos["end"]]
                record(out, version, key, judge.tag(value), want[key], **detail)
                if version == V6:
                    history_verify.compare(value, ledger["cases"][key], sys.platform)
            assert len(keys) == 4
            if version == "v0.4":
                links = binding.check_links(folder, v04_setup(work, approved))
                history_replay.check_replay(work, cli, folder, links, work / "replays.jsonl")
        elif version != V6:
            try:
                legacy.run_one(cli, identity, work, version, want, approved)
            except BaseException:
                diagnostic(work / (version + ".log"))
                raise
            keys = set()
            for line in (work / "ledger.jsonl").read_bytes().splitlines():
                row = json.loads(line)
                key = row["key"]
                assert row["match"] and row["rule"] == version and key not in keys
                record(out, version, key, row["compared"], want[key], registered=row["registered"])
                keys.add(key)
            assert keys == want.keys()
        else:
            run(ROOT / "scripts/v06/history_scan.py", ["--binary", cli, "--save", work],
                raw / "collect.log", cwd=ROOT, env=os.environ)
            shutil.copyfile(raw / "collect.log", work / (version + ".log"))
            history_verify.verify(cli, work)
            primary, aux = judge.load(work, version, identity)
            assert not primary.keys() & aux.keys()
            rows = primary | aux
            keys = rows.keys()
            assert keys == want.keys()
            for key, row in rows.items():
                record(out, version, key, judge.tag(judge.portable(row)), want[key],
                       registration=ledger["cases"][key]["change"])
        if version == "v0.4":
            rows = [json.loads(b) for b in (work / "replays.jsonl").read_bytes().splitlines()]
            assert len(rows) == 21 and Counter(x["symbol"] for x in rows) == {s: 7 for s in binding.SUBJECTS}
            with (out / "replays.jsonl").open("xb") as f:
                for replay in rows:
                    f.write(encode(replay))
        if version == V6:
            links = binding.check_links(folder, ledger["identities"])
            assert len(links) == 3
            save(out / "bindings.json", links)
        legacy.check_pins(cli, identity)
        changed = len(set(approved["reasons"]) & set(keys)) if version == "v0.5" else 0
        versions.append(dict(rule=version, rows=len(keys), registered_v05=changed,
                             seconds=round(time.monotonic() - start, 3)))
        print("PASS history", version, len(keys), flush=True)

    old = sum(r["rows"] for r in versions[:-1])
    explicit = versions[-1]["rows"]
    assert (old, explicit) == ((20, 4) if sample else (2528, 520))
    changed = sum(r["registered_v05"] for r in versions)
    assert sample or changed == 45
    for file in ("ledger.jsonl", "replays.jsonl", "bindings.json"):
        assert (out / file).is_file()
    save(out / "history.json", dict(binary=identity, platform=sys.platform, sample=sample, versions=versions,
                                    legacy=old, explicit=explicit, replays=21, links=3, registered_v05=changed,
                                    registration=history_verify.LOCK_SHA, unregistered=0))


def main():
    os.umask(0o077)
    if not __debug__ or sys.platform not in legacy.TARGETS or sys.version_info < (3, 12):
        raise RuntimeError("native Unix and Python 3.12+ with assertions required")
    if sys.argv[1:] == ["--preflight"]:
        oracle()
        print("Unix history inputs pinned. No cases executed.")
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--raw", type=Path)
    a = parser.parse_args()
    os.environ.update(CARGO_NET_OFFLINE="true", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    os.environ.pop("CARGO_TARGET_DIR", None)
    binary = a.cli.resolve(strict=True)
    assert binary == a.cli and sha(binary) == a.sha256
    a.out.mkdir(mode=0o700)
    out = a.out.resolve(strict=True)
    if a.raw:
        a.raw.mkdir(mode=0o700)
        raw = a.raw.resolve(strict=True)
        assert not raw.is_relative_to(out) and not out.is_relative_to(raw)
        execute(binary, a.sha256, out, raw)
    else:
        with tempfile.TemporaryDirectory(prefix="raw-history-") as tmp:
            execute(binary, a.sha256, out, Path(tmp).resolve(strict=True))


if __name__ == "__main__":
    main()
