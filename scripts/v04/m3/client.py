"""Acquire only the pinned binstall client. The package under test stays local."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile
from install import target

PINS = {
    "aarch64-apple-darwin": ("zip", "8314c340c0fa8c14e86cc3f7201dbb06b6be9a6a734a40b1dbf0e2f8260594c4"),
    "x86_64-pc-windows-msvc": ("zip", "3e70541bcd136ad02c9391e87d385c475ada606940e86c49761ec00c6e7cfe4b"),
    "x86_64-unknown-linux-gnu": ("tgz", "e469056e76921e9b09201e170a84970a62f2bac91cdb6e58db722f5d478cb9fe"),
}


def prepare(work, local=None):
    work.mkdir(mode=0o700)
    host = target()
    ext, expected = PINS[host]
    name = f"cargo-binstall-{host}.{ext}"
    blob = local or work / name
    if local is None:
        subprocess.run(["curl.exe" if sys.platform == "win32" else "curl",
                        "--fail", "--silent", "--show-error", "--location",
                        "--proto", "=https", "--output", blob,
                        f"https://github.com/cargo-bins/cargo-binstall/releases/download/v1.30.0/{name}"],
                       check=True)
    if hashlib.sha256(blob.read_bytes()).hexdigest() != expected:
        raise ValueError("binstall digest")
    dst = work / ("cargo-binstall.exe" if sys.platform == "win32" else "cargo-binstall")
    if ext == "zip":
        with zipfile.ZipFile(blob) as z:
            member, = [p for p in z.namelist() if Path(p).name == dst.name]
            data = z.read(member)
    else:
        with tarfile.open(blob) as z:
            member, = [p for p in z if p.isfile() and Path(p.name).name == dst.name]
            data = z.extractfile(member).read()
    dst.write_bytes(data)
    dst.chmod(0o700)
    print(name, expected, flush=True)
    return dst


if __name__ == "__main__":
    prepare(*(Path(arg).resolve() for arg in sys.argv[1:]))
