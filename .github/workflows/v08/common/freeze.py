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
LOCK = "d1204f1500ca869da75da377d06c1b7ab6d96a0c3dfae457580f7dbb284051f4"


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
    assert output("git", "rev-parse", "v0.6.0^{commit}") == DATA["control"]
    assert output("git", "rev-parse", "95da66d190ceff19b4d81a43076e5b021f0a027a^{tree}") == "369741c5f2ac20d52f34f1d632d685562e081d37"
    for commit in [DATA["sdk"], "867d4cb140593c4f7122aabd991883feb4cae2ae",
                   "b6955e5ec9ca940d7c6657ba9a2db6cfcfaee6e7"]:
        assert output("git", "rev-parse", commit+"^{commit}") == commit
    files = output("git", "ls-files", "-z").rstrip("\0").split("\0")
    assert len(files) == len(DATA["sources"]) == 744
    for f in files:
        assert not Path(f).is_symlink() and sha(Path(f)) == DATA["sources"][f], f
    packages = [tomllib.loads(p.read_text())["package"] for p in ROOT.glob("crates/*/Cargo.toml")]
    assert len(packages) == 5 and all(p["version"] == "0.7.0" and p["publish"] is False for p in packages)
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
    assert {p:sha(Path(p)) for p in DATA["sdk_files"]} == DATA["sdk_files"]
    info["components"] = {}
    sysroot=Path(output("rustc","--print","sysroot")).resolve(strict=True)
    tools={k:Path(output("rustup","which","--toolchain","stable",k)).resolve(strict=True)
           for k in ("cargo","rustc")}
    assert tools["rustc"].parent.parent==sysroot==tools["cargo"].parent.parent
    info["driver_sha256"]={k:sha(p)for k,p in tools.items()}
    for target in DATA["targets"]:
        lib=Path(output("rustc","--print","target-libdir","--target",target)).resolve(strict=True)
        assert lib == sysroot/"lib"/"rustlib"/target/"lib"
        cfg=sorted(output("rustc","--print","cfg","--target",target,"-Cpanic=abort","-Coverflow-checks=yes").splitlines())
        assert {'target_os="none"','target_pointer_width="64"','target_endian="little"','panic="abort"'}<=set(cfg)
        parts={}
        for name in ("core","alloc"):
            p,=lib.glob("lib"+name+"-*.rlib")
            assert p.is_file() and p.resolve().parent==lib
            parts[p.name]=sha(p)
        info["components"][target]=dict(libraries=parts,cfg=cfg,sysroot=hashlib.sha256(str(sysroot).encode()).hexdigest())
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
                "--show-error","--proto","=https","--max-time","120",
                "--output",dest,url],check=True)
    assert sha(dest)==digest, name


def manifest(folder, name):
    with (folder/"SHA256SUMS").open("xb") as fp:
        fp.write((sha(folder/name)+"  "+name+"\n").encode("ascii"))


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
    acquire(file.name,"https://github.com/mashengweiejian-hash/core-s/releases/download/v0.6.0/"+file.name,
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
    # Same remapping and locked installation as scripts/ci.py, plus a Cargo receipt.
    target=temp/"g0-target"
    roots=[Path.home(),Path(os.environ["CARGO_HOME"]),temp,ROOT]
    flags=[f"--remap-path-prefix={p.resolve()}={label}" for p,label in zip(roots,("home","cargo","build","core-s"))]
    build=sp.run(["cargo","install","--locked","--offline","--path","crates/cargo-core",
                  "--root",temp/"core-install","--message-format=json"],
                 env=dict(os.environ,CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags),
                          CARGO_TARGET_DIR=str(target)),stdout=sp.PIPE,check=True)
    log=[json.loads(line) for line in build.stdout.splitlines() if line.startswith(b"{")]
    binaries=[e for e in log if e.get("reason")=="compiler-artifact" and e["target"]["name"]=="cargo-core"
              and "bin" in e["target"]["kind"] and e.get("executable")]
    binary,=binaries
    artifact=Path(binary["executable"])
    assert artifact.name==EXE and artifact.resolve().is_relative_to(target.resolve())
    assert Path(binary["target"]["src_path"]).resolve().is_relative_to(ROOT/"crates/cargo-core")
    (work/"candidate").mkdir()
    cli=work/"candidate"/EXE
    shutil.copyfile(temp/"core-install/bin"/EXE,cli)
    cli.chmod(0o500)
    assert sha(cli)==sha(temp/"core-install/bin"/EXE)
    if artifact.exists(): assert sha(cli)==sha(artifact)
    v=output(cli,"--version")
    assert sha(cli)!=sha(baseline)
    assert v.startswith("cargo-core 0.7.0 (rules v0.6 default,") and "v0.5 and v0.8 opt-in" in v
    assert output(baseline,"--version").startswith("cargo-core 0.6.0 (rules v0.6 default,")
    vsix=work/"bundle/core-s-0.7.0.vsix"
    sp.run([sys.executable,"-Bu","scripts/vscode/package.py","--out",vsix.parent],check=True)
    sp.run([sys.executable,"-Bu","scripts/vscode/package.py","--verify",vsix],check=True)
    assert sha(vsix)==DATA["vsix"]
    # The debug-only process barriers are never compiled into the release candidate.
    sys.path.insert(0,str(ROOT/"scripts/rc_guard"))
    import control
    debug_target=temp/"instrumented"
    compile_cli=sp.run(["cargo","build","-p","cargo-core","--frozen","--message-format=json"],
                       env=dict(os.environ,CARGO_TARGET_DIR=str(debug_target)),stdout=sp.PIPE,check=True)
    events=[json.loads(line) for line in compile_cli.stdout.splitlines()]
    meta=json.loads(output("cargo","metadata","--format-version=1","--frozen","--no-deps"))
    pkg,=[p["id"] for p in meta["packages"] if p["name"]=="cargo-core"]
    src=control.artifact(events,pkg,"cargo-core",debug_target/"debug")
    debug=work/"instrumented"/EXE
    debug.parent.mkdir()
    shutil.copyfile(src,debug)
    debug.chmod(0o500)
    assert sha(debug)==sha(src) and sha(debug)!=sha(cli) and output(debug,"--version")==v
    assert audit()==info
    receipt=dict(vsix=sha(vsix),instrumented=sha(debug),platform=OS,host=HOSTS[OS],tools=info,inputs=LOCK,binary=sha(cli),baseline=RELEASE["binary"],
                 archives=archives,commit=DATA["commit"],tree=DATA["tree"],files=len(DATA["sources"]),
                 version=v,prepare_seconds=round(t-start,3),install_seconds=round(time.monotonic()-t,3))
    save(work/"locks"/(OS+".json"),receipt)
    manifest(work/"locks",OS+".json")
    print("G0",OS,receipt["binary"],flush=True)


def combine(folder, run, revision):
    receipts={key:read(folder/(key+".json")) for key in HOSTS}
    for key,r in receipts.items():
        assert r["platform"]==key and r["host"]==HOSTS[key] and r["inputs"]==LOCK
        assert r["commit"]==DATA["commit"] and r["tree"]==DATA["tree"]
        assert r["archives"]==receipts[OS]["archives"] and len(r["binary"])==64
        assert set(r["tools"]["components"])==set(DATA["targets"])
        assert all(len(v["libraries"])==2 for v in r["tools"]["components"].values())
        assert r["vsix"]==DATA["vsix"] and len(r["instrumented"])==64
        assert r["baseline"]==DATA["release"][key]["binary"]
    assert len({r["binary"] for r in receipts.values()})==3
    return dict(product=DATA["commit"],tree=DATA["tree"],sdk=DATA["sdk_files"],inputs=LOCK,vsix=DATA["vsix"],attempt=1,run=str(run),controller=revision,receipts=receipts)


def check(lock,work):
    r=lock["receipts"][OS]
    assert r==read(work/"locks"/(OS+".json"))
    assert sha(work/"candidate"/EXE)==r["binary"] and sha(work/"release"/EXE)==r["baseline"]
    assert all(sha(work/"archives"/(k+".crate"))==h for k,h in r["archives"].items())
    assert sha(work/"bundle/core-s-0.7.0.vsix")==r["vsix"]==DATA["vsix"]
    assert sha(work/"instrumented"/EXE)==r["instrumented"]
    assert audit()==r["tools"]


if __name__=="__main__":
    work=Path(sys.argv[2]).resolve()
    if sys.argv[1]=="build":
        prepare(work)
    elif sys.argv[1]=="seal":
        folder=Path(sys.argv[3]).resolve()
        for host,os_name in (("linux","Linux"),("win32","Windows")):
            src=folder/("g0-"+os_name)
            file=host+".json"
            assert (src/"SHA256SUMS").read_text()==sha(src/file)+"  "+file+"\n"
            shutil.copyfile(src/file,folder/file)
        lock=combine(folder,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
        check(lock,work)
        save(work/"seal"/"seal.json",lock)
        manifest(work/"seal","seal.json")
    else:
        raise ValueError("unknown stage")
