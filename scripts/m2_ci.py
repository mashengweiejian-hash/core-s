"""Only on the public M2 branch. Pin both the official package and executable."""
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

from m2_measure import EXE, HOST, RELEASE, ROOT, require, sha

ARCHIVES = {
    "x86_64-unknown-linux-gnu": "06a1bb7f536ce934b8b60fd4beff776b1d642e692219379d5c1543556c3230d4",
    "x86_64-pc-windows-msvc": "3b09f115f9fbec37750236d67b5f0044b4312c03e5b2fa1fca7a1339696e118f",
}


def call(*args):
    subprocess.run(args, check=True, cwd=ROOT)


def official():
    ext = "zip" if os.name == "nt" else "tar.gz"
    root = Path(os.environ["RUNNER_TEMP"]) / "official"
    root.mkdir()
    archive = root / f"cargo-core-v0.6.0-{HOST}.{ext}"
    url = "https://github.com/mashengweiejian-hash/core-s/releases/download/v0.6.0/" + archive.name
    call("curl", "--fail", "--silent", "--show-error", "--location", "--output", archive, url)
    require(sha(archive) == ARCHIVES[HOST], "release package mismatch")
    binary = root / EXE
    if os.name == "nt":
        with zipfile.ZipFile(archive) as z:
            image = z.read(EXE)
    else:
        with tarfile.open(archive) as z:
            image = z.extractfile(EXE).read()
    with binary.open("xb") as f:
        f.write(image)
    binary.chmod(0o500)
    require(sha(binary) == RELEASE, "release binary mismatch")
    return binary


def run():
    assert os.environ["GITHUB_REF"] == "refs/heads/dev/v0.7-m2"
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
