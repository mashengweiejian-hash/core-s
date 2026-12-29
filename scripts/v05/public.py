"""Replay the public G2 library baseline and the independent starter controls."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ARCHIVE = "pkg-config-0.3.34"
SHA = "f6b464fbc74e149a392436b17d523f769e057cb6877f6a5c4618bc6f11800548"
REV = "a8852cc148f8f7d504bf3a62444c298dcd3637f0"
ROOTS = ("find_library", "probe_library", "target_supported", "get_variable")
ATTR = b"#[core_contracts::contract(no_panic)]\n"
CONTROL = [
    ("clean", "", 0, None),
    ("panic", "panic!();", 1, ("PANIC", "EXPLICIT_PANIC")),
    ("panic-literal", 'panic!("capacity exceeded");', 2, ("UNKNOWN", "UNSUPPORTED_STATEMENT")),
    ("box", "let _heap = Box::new(amount);", 1, ("ALLOC", "EXPLICIT_HEAP_REQUEST")),
    ("vec", "let _heap = vec![amount];", 2, ("UNKNOWN", "UNSUPPORTED_EXPRESSION")),
]


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cached(name, digest):
    cache = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")) / "registry/cache"
    for p in cache.glob("*/" + name + ".crate"):
        if sha(p) == digest:
            return p
    raise FileNotFoundError(f"Missing {name}.crate with locked digest")


def unpack(archive, name, digest, dest):
    require(sha(archive) == digest, "archive mismatch")
    with tarfile.open(archive) as arc:
        require(all(e.name.startswith(name + "/") and (e.isfile() or e.isdir())
                    for e in arc), "unexpected archive member")
        arc.extractall(dest, filter="data")
    return dest / name


def prepare(base, cli):
    # Supply only the four third-party sources in the reviewed SDK closure.
    src = base / "sources"
    for p in tomllib.loads((ROOT / "examples/starter/Cargo.lock").read_text())["package"]:
        if "checksum" in p:
            name = p["name"] + "-" + p["version"]
            d = unpack(cached(name, p["checksum"]), name, p["checksum"], src)
            files = {f.relative_to(d).as_posix(): sha(f) for f in d.rglob("*") if f.is_file()}
            (d / ".cargo-checksum.json").write_text(json.dumps(dict(files=files, package=p["checksum"])))
    for sdk in ("core-contracts", "core-spec"):
        shutil.copytree(ROOT / "crates" / sdk, base / "crates" / sdk,
                        ignore=shutil.ignore_patterns("target"))
    home, owner = base / "cargo", base / "owner"
    home.mkdir()
    owner.mkdir(mode=0o700)
    # The frozen preflight allows only source tables. Enforce offline mode
    # for Cargo and every child in the environment below.
    (home / "config.toml").write_text('[source.crates-io]\nreplace-with = "sealed"\n'
                                      '[source.sealed]\ndirectory = ' + json.dumps(src.as_posix())
                                      + '\n', newline='\n')
    env = dict(os.environ, CARGO_HOME=str(home), CARGO_NET_OFFLINE="true",
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               HOME=str(owner), USERPROFILE=str(owner), CARGO_TARGET_DIR=str(base / "target"),
               PATH=str(cli.parent) + os.pathsep + os.environ["PATH"])
    require(Path(shutil.which("cargo-core", path=env["PATH"])).samefile(cli), "CLI resolution")
    return env
