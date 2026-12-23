#!/usr/bin/env python3
"""G2 on Unix. Only populate fresh temporary directories. Never build the checker."""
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

FIXTURES = Path(__file__).resolve().with_name("regression")
ROOT = FIXTURES.parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unpack(work):
    for line in (FIXTURES / "inputs.sha256").read_text().splitlines():
        expected, name = line.split("  ")
        assert digest(FIXTURES / name) == expected, name
    shutil.copytree(FIXTURES, work / "tests")
    for name, source in json.loads((FIXTURES / "projects.json").read_text()).items():
        file = work / name
        assert file.resolve().is_relative_to(work) and not file.exists()
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(source.encode())
    cases = json.loads((FIXTURES / "l1.json").read_text())
    for name, rows in cases.items():
        folder = work / "validation" / name
        assert folder.resolve().is_relative_to(work)
        folder.mkdir(parents=True)
        for row in rows:
            file = folder / row["file"]
            assert file.parent == folder and not file.exists()
            file.write_bytes(row.pop("source").encode())
        (folder / "oracle.json").write_text(json.dumps(rows))
    assert sum(map(len, cases.values())) == 172
    return list(cases)


def summary(out, identity):
    def read(name):
        return json.loads((out / (name + ".json")).read_bytes())

    for name, size in {"four": 4, "boundaries": 52, "edges": 5,
                       "agent": 25, "events": 2, "differential": 52}.items():
        assert len(read(name)) == size, name
    rows = read("differential")
    assert all(r["incremental"] == r["cold"] and r["origin"] == "empty_target"
               and r["binary"] == identity for r in rows)
    assert Counter(r["cold"]["status"] for r in rows) == dict(PASS=38, REJECT=9, UNKNOWN=5)
    assert len(read("transactions")["concurrent"]) == 6
    for name, size in {"pilot": 18, "portability": 12, "records": 21}.items():
        record = read(name)
        assert record["sha256"] == identity and len(record["runs"]) == size


def run(work, args):
    order = unpack(work)
    for directory in ("bin", ".cargo", "results", "tmp", "out", "home"):
        (work / directory).mkdir()
    binary = work / "bin/cargo-core"
    shutil.copy2(args.binary, binary)
    identity = digest(args.binary)
    assert identity == digest(binary)
    print("G2", args.rules, identity, flush=True)
    (work / "results/seal.json").write_text(json.dumps(dict(sha256=identity, replay_order=order)))
    subprocess.run(["cargo", "vendor", "--quiet", "--offline", "--locked", str(work / "vendor")],
                   check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    (work / ".cargo/config.toml").write_text(
        '[net]\noffline = true\n[source.crates-io]\nreplace-with = "vendored"\n'
        '[source.vendored]\ndirectory = "vendor"\n')
    env = dict(os.environ, TMPDIR=str(work / "tmp"), CORE_BIN=str(binary),
               CORE_TEST_RULES=args.rules, CARGO_NET_OFFLINE="true",
               CARGO_HOME=str(work / "home"), PYTHONUNBUFFERED="1")
    env.pop("CARGO_TARGET_DIR", None)
    out = work / "out"

    def test(name, *params):
        subprocess.run([sys.executable, "-B", "tests/" + name + ".py", *params],
                       cwd=work, env=env, check=True)
        assert identity == digest(binary) == digest(args.binary)

    if args.part != "extended":
        test("prove", out)
        test("replay", "--extended", "--out", out)
        test("edges", out / "edges.json")
        test("cache", out)
        test("transactions", out / "transactions.json")
        for name in ("pilot", "portability", "records"):
            test(name, out)
        summary(out, identity)
    if args.part != "history":
        test("extra")
    if args.save:
        shutil.copytree(out, args.save)
    print("G2 PASS", args.part, args.rules, identity, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", required=True, choices=["v0.1", "v0.2", "v0.3", "v0.4"])
    parser.add_argument("--binary", type=Path, default=shutil.which("cargo-core"))
    parser.add_argument("--part", choices=["history", "extended", "all"], default="all")
    parser.add_argument("--save", type=Path)
    options = parser.parse_args()
    if not __debug__ or not options.binary or os.name != "posix":
        parser.error("use Unix, assertions enabled, with an installed cargo-core")
    with tempfile.TemporaryDirectory(prefix="core-g2-") as folder:
        run(Path(folder).resolve(), options)
