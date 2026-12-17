#!/usr/bin/env python3
"""Build and consume local crate archives. No registry upload and no global Cargo config."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile

from e2e import ROOT, require, swap

ORDER = ("core-spec", "core-contracts", "core-engine", "core-verify", "cargo-core")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def supply(archive, source):
    """Convert one locally verified Cargo archive to a temporary directory source."""
    folder = source / archive.stem
    folder.mkdir()
    files = {}
    with tarfile.open(archive, "r:gz") as package:
        for member in package:
            name = PurePosixPath(member.name)
            require(member.isfile() and len(name.parts) >= 2
                    and name.parts[0] == archive.stem and ".." not in name.parts, "invalid package entry")
            rel = PurePosixPath(*name.parts[1:]).as_posix()
            require(rel not in files and rel != ".cargo-checksum.json", "duplicate or reserved entry")
            dst = folder / rel
            dst.parent.mkdir(exist_ok=True, parents=True)
            dst.write_bytes(package.extractfile(member).read())
            files[rel] = sha(dst)
    for license_file in ("LICENSE-MIT", "LICENSE-APACHE"):
        require(files.get(license_file) == sha(ROOT / license_file), "license mismatch")
    (folder / ".cargo-checksum.json").write_text(json.dumps({"files": files, "package": sha(archive)}))
    print(archive.name, sha(archive), flush=True)


def check(base):
    sources, target = base / "sources", base / "build"
    env = dict(os.environ, CARGO_NET_OFFLINE="true", CARGO_TARGET_DIR=str(target))

    def cargo(*args, cwd=ROOT, capture=False):
        return subprocess.run(["cargo", *args], cwd=cwd, env=env, check=True,
                              stdout=subprocess.PIPE if capture else None).stdout

    metadata = json.loads(cargo("metadata", "--no-deps", "--format-version=1", "--frozen", capture=True))
    versions = {p["name"]: p["version"] for p in metadata["packages"]}
    require(set(versions) == set(ORDER) and len(set(versions.values())) == 1, "workspace versions")
    version = versions["cargo-core"]
    cargo("vendor", "--locked", "--offline", str(sources), capture=True)
    home = base / "cargo"
    home.mkdir()
    config = home / "config.toml"
    config.write_text('[source.crates-io]\nreplace-with = "review"\n[source.review]\ndirectory = '
                      + json.dumps(str(sources), ensure_ascii=False) + "\n")
    for name in ORDER:
        cargo("package", "-p", name, "--locked", "--offline", "--allow-dirty", "--config", str(config))
        supply(target / "package" / f"{name}-{version}.crate", sources)

    # Detach the client from both the workspace path dependencies and the original Cargo home.
    demo = ROOT / "examples" / "starter"
    client = base / "consumer"
    for directory in ("src", "tests"):
        shutil.copytree(demo / directory, client / directory)
    manifest = swap((demo / "Cargo.toml").read_text(), 'path = "../../crates/core-contracts", ', "")
    (client / "Cargo.toml").write_text(manifest)
    prefix = base / "install"
    env.update(CARGO_HOME=str(home), CARGO_TARGET_DIR=str(base / "consumer-target"))
    cargo("install", "--path", str(sources / f"cargo-core-{version}"), "--locked", "--offline",
          "--root", str(prefix), cwd=client)
    env["PATH"] = str(prefix / "bin") + os.pathsep + env["PATH"]
    installed = prefix / "bin" / ("cargo-core.exe" if os.name == "nt" else "cargo-core")
    found = shutil.which("cargo-core", path=env["PATH"])
    require(found and installed.samefile(found), "wrong CLI")
    cargo("generate-lockfile", "--offline", cwd=client)
    cargo("test", "--workspace", "--frozen", cwd=client)
    for args, status in ((["check"], "PASS"), (["verify", "meter::spend", "--seed", "7"], "BOUNDED_PASS")):
        result = json.loads(cargo("core", *args, "--json", cwd=client, capture=True))
        require(result["status"] == status, "registry consumer")
        print("version-only consumer", args[0], status, flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="core-package-") as tmp:
        check(Path(tmp).resolve())
