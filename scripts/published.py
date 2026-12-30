"""Verify the release manifest before selecting any executable or SDK input."""
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import tarfile
import tomllib
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SUMS = "3dc41580eeb4c42c45ceb1b83d9fb61c2a7de2b356f4c400158fe2b1bf113285"
HOSTS = {
    "Darwin": ("aarch64-apple-darwin", "1c53c8eef271be7ca2c4ce44dee3232b27a3986fd1e4eeb4399171d4ca1bb23b"),
    "Linux": ("x86_64-unknown-linux-gnu", "62cb595b0a20c0ffb9977f95e72e1aa93aa33bdeb4835782c05d1a9d5d6518cb"),
    "Windows": ("x86_64-pc-windows-msvc", "8f6202c4d77917c4f933ea58368fd70bc02b97ed3988afacc3f0187d873ba84c"),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sdk_08(raw: bytes) -> bytes:
    return re.sub(rb'(\bversion\s*=\s*"=?)1\.0\.0"', rb'\g<1>0.8.0"', raw)


def fetch(name, expected):
    if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
        repo = tomllib.loads((ROOT / "crates/cargo-core/Cargo.toml").read_text())["package"]["repository"]
        with urllib.request.urlopen(repo + "/releases/download/v0.8.0/" + name, timeout=90) as response:
            data = response.read(128 << 20)
    else:
        data = (Path(os.environ["CORE_G3_ASSETS"]).resolve(strict=True) / name).read_bytes()
    if digest(data) != expected:
        raise ValueError("archive mismatch " + name)
    return data


def published(folder):
    if not __debug__:
        raise RuntimeError("assertions required")
    sums = fetch("SHA256SUMS", SUMS)
    pins = {name: value for value, name in (s.split("  ") for s in sums.decode("ascii").splitlines())}
    assert len(pins) == 8
    host, expected = HOSTS[platform.system()]
    suffix = ".zip" if os.name == "nt" else ".tar.gz"
    package = "cargo-core-v0.8.0-" + host + suffix
    exe = "cargo-core.exe" if os.name == "nt" else "cargo-core"
    archive = io.BytesIO(fetch(package, pins[package]))
    if os.name == "nt":
        with zipfile.ZipFile(archive) as z:
            member, = [n for n in z.namelist() if Path(n).name == exe]
            image = z.read(member)
    else:
        with tarfile.open(fileobj=archive) as z:
            member, = [n for n in z if n.isfile() and Path(n.name).name == exe]
            image = z.extractfile(member).read()
    assert digest(image) == expected == pins[host + "/" + exe]
    source = "core-s-0.8.0.tar.gz"
    sdk = {}
    with tarfile.open(fileobj=io.BytesIO(fetch(source, pins[source]))) as z:
        for crate in ("core-spec", "core-contracts"):
            for name in ("Cargo.toml", "src/lib.rs"):
                key = "crates/" + crate + "/" + name
                raw = z.extractfile("core-s-0.8.0/" + key).read()
                local = (ROOT / key).read_bytes()
                assert raw == (sdk_08(local) if name == "Cargo.toml" else local), key
                sdk[key] = digest(raw)
    dest = folder / "official-0.8.0"
    dest.mkdir()
    path = dest / exe
    with path.open("xb") as out:
        out.write(image)
    path.chmod(0o500)
    assert digest(path.read_bytes()) == expected
    print("G3-RECORD", json.dumps(dict(case="official", manifest=SUMS, archive=pins[package],
                                       binary=expected, source=pins[source], sdk=sdk)), flush=True)
    return path
