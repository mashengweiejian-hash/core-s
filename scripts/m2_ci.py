"""Cost input verification. Pin both the official package and executable."""
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

from m2_measure import EXE, HOST, RELEASE, ROOT, require, sha

from published import published


def call(*args):
    subprocess.run(args, check=True, cwd=ROOT)


def official():
    return published(Path(os.environ["RUNNER_TEMP"]))


def run():
    assert os.environ["GITHUB_REF"] == "refs/heads/dev/v1.0-m3"
    assert os.environ["GITHUB_RUN_ATTEMPT"] == "1"
    assert sys.argv[1:] in (["measure"], ["smoke"], ["native"])
    mode = sys.argv[1]
    out = Path(os.environ["RUNNER_TEMP"]) / "m2-output"
    call("cargo", "fetch", "--locked")
    call("cargo", "fetch", "--locked", "--manifest-path", "examples/starter/Cargo.toml")
    os.environ["CARGO_NET_OFFLINE"] = "true"
    if mode == "native":
        return call(sys.executable, "-Bu", "scripts/check_m2_windows.py", "--out", out / "windows.json")

    binary = official()
    call("cargo", "build", "--release", "--frozen", "-p", "cargo-core")
    call(sys.executable, "-Bu", "scripts/m2_bench.py", "--candidate", ROOT / "target/release" / EXE,
         "--release", binary, "--out", out, *(["--smoke"] if mode == "smoke" else []))


if __name__ == "__main__":
    run()
