#!/usr/bin/env python3
"""Verify a complete, isolated Unix history run against the reviewed M5 ledger."""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import history_rows as judge
from history_scan import RULE, regress

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/v04"))
from history_identity import check_links

LOCK = ROOT / "docs/v0.6/history.json"
LOCK_SHA = "79a63a5e853371223b23224fc169f69c38d09d2fbd2ce972f72f208f5e55bbd9"
# Approved v0.5 full-row digests, computed independently of the new run.
APPROVED = {
    "darwin": "23dbade21d218924b461acd3062dfdda505d20e66b259fb48a8143c0a5403749",
    "linux": "bbda1f0213e8a1d0925b9d334638c6c28cd2f4e1a746d9c177b1fee70591be92",
}


def read(path):
    def distinct(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON field")
        return obj

    return json.loads(path.read_bytes(), object_pairs_hook=distinct)


def registration():
    if not __debug__:
        raise RuntimeError("assertions disabled")
    assert regress.digest(LOCK) == LOCK_SHA, "changed registration"
    ledger = read(LOCK)
    assert ledger["schema"] == "core.history.v06"
    assert ledger["baseline"] == "v0.5" and ledger["rules"] == RULE
    assert ledger["approved_v05"] == APPROVED
    for name, expected in ledger["files"].items():
        assert regress.digest(ROOT / name) == expected, name
    cases = ledger["cases"]
    assert len(cases) == 520
    for platform in APPROVED:
        for index, expected in enumerate([APPROVED[platform], ledger["expected_v06"][platform]]):
            assert judge.tag({k: v[platform][index] for k, v in cases.items()}) == expected
    return ledger


def check_rule(obj):
    """Authenticate and remove only explicit rule echoes to recover old rows."""
    if isinstance(obj, list):
        return sum(map(check_rule, obj))
    if not isinstance(obj, dict):
        return 0
    count = 0
    if obj.get("schema") == "core.agent.v1":
        assert obj.pop("rules") == RULE
        count = 1
    return count + sum(map(check_rule, obj.values()))


def compare(record, expected, platform):
    before, after = expected[platform]
    assert judge.tag(record) == after, "full v0.6 record mismatch"
    # Reverse every registered field change, checking the new value first.
    item = deepcopy(record)
    edits = expected.get("edits", [])
    if platform == "linux":
        edits = expected.get("linux_edits", edits)
    for path, old, new in edits:
        assert path and len(old) <= 1 and len(new) <= 1
        node = item
        for name in path[:-1]:
            node = node[name]
        key = path[-1]
        if new:
            assert judge.tag(node[key]) == judge.tag(new[0])
        else:
            assert isinstance(node, dict) and key not in node
        if old:
            node[key] = deepcopy(old[0])
        else:
            del node[key]
    assert check_rule(item) == expected["rules"]
    assert judge.tag(item) == before, "old record not reconstructed"


def stamp(text):
    instant = datetime.fromisoformat(text)
    assert instant.tzinfo == timezone.utc and instant.isoformat() == text


def audit_files(path, cases):
    names = {group + ".json" for group in (
        "history", "fresh-a", "fresh-b", "blind-a", "blind-b", "arithmetic",
        "controls", "boundaries", "edges", "events", "differential", "agent",
        "four", "pilot", "records", "portability", "transactions",
    )}
    for group in ["development", "new-families", "ops-dev", "ops-new", "changes"]:
        names.update(key + ".json" for key in cases if key.startswith(group + "/"))
        if group != "changes":
            names.add(group + "/rows.json")
            rows = read(path / group / "rows.json")
            assert len(rows) == len(read(ROOT / "scripts/regression" / (group + ".json")))
            assert len({row["case"] for row in rows}) == len(rows)
            for row in rows:
                key = group + "/" + row["case"]
                assert key in cases
                raw = read(path / (key + ".json"))
                assert row == {k: v for k, v in raw.items() if k not in ("verified", "response")}
    # The original judge recognizes 2026 stamps. Check the exact grammar
    # emitted by prove.stamp before that normalization, including in 2026.
    suites = read(ROOT / "scripts/regression/l1.json")
    assert sum(map(len, suites.values())) == 172
    for group, inputs in suites.items():
        raw = read(path / (group + ".json"))
        assert len(raw) == len(inputs)
        for row in raw:
            stamp(row["start"])
            stamp(row["end"])
    names.update(f.name for f in path.glob("ce_*.json"))
    actual = set()
    for file in path.rglob("*.json"):
        assert file.is_file() and not file.is_symlink()
        read(file)
        actual.add(file.relative_to(path).as_posix())
    assert actual == names, "missing or unexpected JSON files"
    return set(suites)


def verify(binary, folder):
    ledger = registration()
    platform = sys.platform
    assert platform in APPROVED, platform
    path = folder / RULE
    assert not (folder / "failed").exists()
    identity = regress.digest(binary)
    suites = audit_files(path, ledger["cases"])
    regress.summary(path, identity)
    links = check_links(path, ledger["identities"])
    assert len(links) == 3
    primary, extra = judge.load(folder, RULE, identity)
    assert not (primary.keys() & extra.keys())
    rows = primary | extra
    cases = ledger["cases"]
    assert rows.keys() == cases.keys(), "missing or unexpected historical cases"
    bad = []
    for name, expected in cases.items():
        row = rows[name] if platform == "darwin" else judge.portable(rows[name])
        if name.split("/")[0] in suites:
            # Apply identical normalization after the calendar year changes.
            for key in ("start", "end"):
                if row[key] != "<time>":
                    stamp(row[key])
                    row[key] = "<time>"
        try:
            compare(row, expected, platform)
        except (AssertionError, KeyError, IndexError, TypeError):
            bad.append(name)
    if bad:
        raise SystemExit("unregistered differences: " + ", ".join(bad))
    print(platform, RULE, "520/520, 3/3 replay bindings", identity)
    print(dict(Counter(r["change"] for r in cases.values())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--save", type=Path, required=True)
    parser.add_argument("--collect", action="store_true", help="run in a new folder before verification")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    if args.collect:
        from history_parallel import collect
        registration()
        collect(binary, args.save.resolve())
    verify(binary, args.save.resolve(strict=True))
