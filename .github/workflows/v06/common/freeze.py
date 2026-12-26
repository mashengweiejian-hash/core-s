"""Single-attempt G0. Each host keeps and executes its own native binaries."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tarfile
import time
import tomllib
import zipfile

if not __debug__ or sys.version_info < (3, 12):
    raise SystemExit("Use Python 3.12+ with assertions")
HERE = Path(__file__).resolve().parent
ROOT = Path.cwd().resolve()
HOSTS = {"darwin": "aarch64-apple-darwin", "win32": "x86_64-pc-windows-msvc",
         "linux": "x86_64-unknown-linux-gnu"}
OS = sys.platform
EXE = "cargo-core.exe" if OS == "win32" else "cargo-core"
LOCK = "e481dfe8cfa3c7655e1e02f8b51cf1b92b36466ff73b8b4299d8b6b56d91636b"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("xb") as fp:
        fp.write((json.dumps(data, indent=2, sort_keys=True) + "\n").encode())


def output(*args):
    return sp.check_output(args, text=True).strip()


assert sha(HERE/"inputs.json") == LOCK
DATA = read(HERE/"inputs.json")
RELEASE = DATA["release"][OS]


def audit():
    assert output("git", "rev-parse", "HEAD") == DATA["commit"]
    assert output("git", "rev-parse", "HEAD^{tree}") == DATA["tree"]
    assert output("git", "rev-parse", "--is-shallow-repository") == "false"
    assert not output("git", "status", "--porcelain")
    assert output("git", "rev-parse", "v0.5.0^{commit}") == DATA["control"]
    assert output("git", "rev-parse", "95da66d190ceff19b4d81a43076e5b021f0a027a^{tree}") == "369741c5f2ac20d52f34f1d632d685562e081d37"
    for commit in [DATA["sdk"], "867d4cb140593c4f7122aabd991883feb4cae2ae",
                   "b6955e5ec9ca940d7c6657ba9a2db6cfcfaee6e7"]:
        assert output("git", "rev-parse", commit+"^{commit}") == commit
    files = output("git", "ls-files", "-z").rstrip("\0").split("\0")
    assert len(files) == len(DATA["sources"]) == 655
    for f in files:
        assert not Path(f).is_symlink() and sha(Path(f)) == DATA["sources"][f], f
    packages = [tomllib.loads(p.read_text())["package"] for p in ROOT.glob("crates/*/Cargo.toml")]
    assert len(packages) == 5 and all(p["version"] == "0.5.0" and p["publish"] is False for p in packages)
    assert OS in HOSTS and os.environ["CARGO_NET_OFFLINE"] == "true"
    assert not any(os.environ.get(k) for k in ("RUSTC_WRAPPER","RUSTC_WORKSPACE_WRAPPER",
                                               "CARGO_ENCODED_RUSTFLAGS","RUSTFLAGS","CARGO_TARGET_DIR"))
    for path in [ROOT / "Cargo.lock", *sorted(ROOT.glob("examples/*/Cargo.lock"))]:
        for pkg in tomllib.loads(path.read_text())["package"]:
            if "checksum" in pkg:
                name = pkg["name"]+"-"+pkg["version"]+".crate"
                cache = Path(os.environ["CARGO_HOME"])/"registry/cache"
                assert any(sha(p)==pkg["checksum"] for p in cache.glob("*/"+name)), name
    if OS == "darwin":
        path = Path(os.environ["RUNNER_TEMP"])
        assert os.environ["MAC_DEV_QUEUE"] == "1" and path == Path(os.environ["TMPDIR"]) == path.resolve()
        assert path.stat().st_dev == Path.home().stat().st_dev
    info = {k:output(*v) for k,v in {"rustc":("rustc","-vV"), "cargo":("cargo","-V"),
            "clippy":("cargo","clippy","--version"), "rustfmt":("rustfmt","--version")}.items()}
    assert "host: "+HOSTS[OS] in info["rustc"].splitlines()
    return info


def acquire(name, url, digest, dest):
    if OS == "darwin":
        path = Path(os.environ["FROZEN_ARCHIVES"])/name
        if not path.is_file():
            path = Path(os.environ["FROZEN_RELEASE"])/name
        if not path.is_file():
            path, = [p for p in (Path(os.environ["CARGO_HOME"])/"registry/cache").glob("*/"+name)
                     if sha(p)==digest]
        shutil.copyfile(path,dest)
    else:
        sp.run(["curl.exe" if OS=="win32" else "curl","--fail","--location","--silent",
                "--show-error","--proto","=https","--retry","3","--max-time","120",
                "--output",dest,url],check=True)
    assert sha(dest)==digest, name


def prepare(work):
    work.mkdir(mode=0o700)
    start = time.monotonic()
    info = audit()
    catalog = read(ROOT/"docs/v0.6/pilots.json")["projects"]
    archives = {key:v["archive"] for key,v in catalog.items()}
    archives["pkg-config-0.3.34"] = "f6b464fbc74e149a392436b17d523f769e057cb6877f6a5c4618bc6f11800548"
    assert len(archives)==8
    (work/"archives").mkdir()
    for key,digest in archives.items():
        package=key.rsplit("-",1)[0]
        name=key+".crate"
        acquire(name,"https://static.crates.io/crates/"+package+"/"+name,digest,work/"archives"/name)
    file=work/RELEASE["name"]
    acquire(file.name,"https://github.com/mashengweiejian-hash/core-s/releases/download/v0.5.0/"+file.name,
            RELEASE["archive"],file)
    (work/"release").mkdir()
    baseline=work/"release"/EXE
    if OS=="win32":
        with zipfile.ZipFile(file) as z:
            baseline.write_bytes(z.read(EXE))
    else:
        with tarfile.open(file) as source:
            baseline.write_bytes(source.extractfile(EXE).read())
    baseline.chmod(0o500)
    assert sha(baseline)==RELEASE["binary"]
    t=time.monotonic()
    temp=Path(os.environ["RUNNER_TEMP"])
    assert not (temp/"core-install").exists()
    sp.run([sys.executable,"-Bu","scripts/ci.py","install"], check=True,
           env=dict(os.environ,GITHUB_PATH=str(work/"install-path"),CARGO_TARGET_DIR=str(temp/"g0-target")))
    (work/"candidate").mkdir()
    cli=work/"candidate"/EXE
    shutil.copyfile(temp/"core-install/bin"/EXE,cli)
    cli.chmod(0o500)
    assert sha(cli)==sha(temp/"core-install/bin"/EXE)
    v=output(cli,"--version")
    assert v.startswith("cargo-core 0.5.0 (rules v0.5 default,") and "v0.6" in v
    assert output(baseline,"--version").startswith("cargo-core 0.5.0 (rules v0.5 default,")
    assert audit()==info
    receipt=dict(platform=OS,host=HOSTS[OS],tools=info,inputs=LOCK,binary=sha(cli),baseline=RELEASE["binary"],
                 archives=archives,commit=DATA["commit"],tree=DATA["tree"],files=len(DATA["sources"]),
                 version=v,prepare_seconds=round(t-start,3),install_seconds=round(time.monotonic()-t,3))
    save(work/"locks"/(OS+".json"),receipt)
    print("G0",OS,receipt["binary"],flush=True)


def combine(folder, run, revision):
    receipts={key:read(folder/(key+".json")) for key in HOSTS}
    for key,r in receipts.items():
        assert r["platform"]==key and r["host"]==HOSTS[key] and r["inputs"]==LOCK
        assert r["commit"]==DATA["commit"] and r["tree"]==DATA["tree"]
        assert r["archives"]==receipts[OS]["archives"] and len(r["binary"])==64
        assert r["baseline"]==DATA["release"][key]["binary"]
    assert len({r["binary"] for r in receipts.values()})==3
    return dict(run=str(run),controller=revision,receipts=receipts)


def check(lock,work):
    r=lock["receipts"][OS]
    assert r==read(work/"locks"/(OS+".json"))
    assert sha(work/"candidate"/EXE)==r["binary"] and sha(work/"release"/EXE)==r["baseline"]
    assert all(sha(work/"archives"/(k+".crate"))==h for k,h in r["archives"].items())
    assert audit()==r["tools"]


if __name__=="__main__":
    work=Path(sys.argv[2]).resolve()
    if sys.argv[1]=="build":
        prepare(work)
    elif sys.argv[1]=="seal":
        folder=Path(sys.argv[3]).resolve()
        lock=combine(folder,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
        check(lock,work)
        save(work/"seal"/"seal.json",lock)
    else:
        raise ValueError("unknown stage")
