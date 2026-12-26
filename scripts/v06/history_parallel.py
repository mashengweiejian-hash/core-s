#!/usr/bin/env python3
"""Collect all 520 Unix v0.6 records once, with one isolated root per whole group."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from history_scan import RULE, adapt, regress

# Each group runs unmodified sequences, including 52 fresh targets and the
# transaction barrier. No process shares Cargo state, output or a temp tree.
GROUPS = {
    "cache": ["cache"],
    "input": ["prove", "edges"],
    "extra": ["extra", "replay"],
    "runtime": ["transactions", "pilot", "portability", "records"],
}


def batch(name, root, save, cli, identity):
    work = root / name
    shutil.copytree(root / "seed", work)
    binary = work / "bin/cargo-core"
    out = work / "out"
    env = dict(os.environ, TMPDIR=str(work / "tmp"), CORE_BIN=str(binary),
               CORE_TEST_RULES=RULE, CARGO_NET_OFFLINE="true",
               CARGO_HOME=str(work / "home"), PYTHONUNBUFFERED="1")
    env.pop("CARGO_TARGET_DIR", None)
    params = {"extra": [], "replay": ["--extended", "--out", out],
              "edges": [out / "edges.json"], "transactions": [out / "transactions.json"]}
    with (save / (name + ".log")).open("x") as log:
        for case in GROUPS[name]:
            assert regress.digest(binary) == identity == regress.digest(cli)
            print("START", name, case, flush=True)
            subprocess.run([sys.executable, "-B", "tests/" + case + ".py",
                            *params.get(case, [out])], cwd=work, env=env, check=True,
                           stdout=log, stderr=subprocess.STDOUT)
            assert regress.digest(binary) == identity == regress.digest(cli)
            print("PASS", name, case, flush=True)


def collect(cli, save):
    if not __debug__ or sys.platform not in ("darwin", "linux"):
        raise RuntimeError("Unix with assertions enabled required")
    save.mkdir(parents=True)
    identity = regress.digest(cli)
    print("G2", RULE, identity, flush=True)
    with tempfile.TemporaryDirectory(prefix="history06-") as tmp:
        root = Path(tmp).resolve()
        seed = root / "seed"
        seed.mkdir()
        order = regress.unpack(seed)
        adapt(seed)
        for name in ("bin", ".cargo", "results", "tmp", "out", "home"):
            (seed / name).mkdir()
        shutil.copy2(cli, seed / "bin/cargo-core")
        (seed / "results/seal.json").write_text(json.dumps(dict(sha256=identity, replay_order=order)))
        subprocess.run(["cargo", "vendor", "--quiet", "--offline", "--locked", str(seed / "vendor")],
                       check=True, cwd=regress.ROOT, stdout=subprocess.DEVNULL)
        (seed / ".cargo/config.toml").write_text(
            '[net]\noffline = true\n[source.crates-io]\nreplace-with = "vendored"\n'
            '[source.vendored]\ndirectory = "vendor"\n')
        try:
            with ThreadPoolExecutor(max_workers=len(GROUPS)) as pool:
                tasks = [pool.submit(batch, name, root, save, cli, identity) for name in GROUPS]
                for task in tasks:
                    task.result()
            output = root / "complete"
            output.mkdir()
            for name in GROUPS:
                for path in (root / name / "out").iterdir():
                    target = output / path.name
                    assert not target.exists(), path.name
                    if path.is_dir():
                        shutil.copytree(path, target)
                    else:
                        shutil.copyfile(path, target)
            assert identity == regress.digest(cli)
            regress.summary(output, identity)
            shutil.copytree(output, save / RULE)
        except BaseException:
            for name in GROUPS:
                path = root / name / "out"
                if path.is_dir():
                    shutil.copytree(path, save / "failed" / name)
            raise
    line = f"G2 PASS all {RULE} {identity}"
    (save / (RULE + ".log")).write_text(line + "\n")
    print(line, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--save", type=Path, required=True)
    options = parser.parse_args()
    collect(options.binary.resolve(strict=True), options.save.resolve())
