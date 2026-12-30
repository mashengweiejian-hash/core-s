"""Single-attempt G0. Each host keeps and executes its own native binaries."""
import hashlib
import official_assets as assets
from urllib.parse import urlunsplit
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
LOCK = "37bdf2fec078a25178dfd8bd03bd54f76c41d16e49c63e5009c103128f1620ac"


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
    for rev in ("867d4cb140593c4f7122aabd991883feb4cae2ae",
                "b6955e5ec9ca940d7c6657ba9a2db6cfcfaee6e7", "f3976f3f13717604f9cc12715bae8af123c7bb19"):
        assert output("git","rev-parse",rev+"^{commit}") == rev
    sources = output("git","ls-files","-z").rstrip("\0").split("\0")
    assert len(sources)==DATA["files"]==729 and not any(Path(k).is_symlink() for k in sources)
    assert canonical({k:sha(Path(k)) for k in sources})==DATA["source_set"]
    for k,h in {**DATA["contracts"], **DATA["locks"]}.items():
        assert sha(Path(k))==h
    assert canonical({p:output("git","rev-parse","HEAD:"+p) for p in ["Cargo.toml","Cargo.lock","crates"]})==DATA["source_tree"]
    assert len(DATA["packages"])==16
    for k,name in DATA["packages"].items():
        p=tomllib.loads(Path(k).read_text())["package"]
        assert (p["name"],p["version"],p["publish"])==(name,"0.8.0",False)
    native_slots()
    assert sha(HERE.parent/"cost/run.py")==DATA["cost_driver"]
    assert {k:{f:q[f] for f in ("name","version","sha256hash")} for k,q in read(ROOT/"scripts/vscode/editor.json").items()}==DATA["editor"]
    assert OS in DATA["active_hosts"] and os.environ["CARGO_NET_OFFLINE"] == "true"
    assert not any(os.environ.get(k) for k in ("RUSTC_WRAPPER","RUSTC_WORKSPACE_WRAPPER",
                                               "CARGO_ENCODED_RUSTFLAGS","RUSTFLAGS","CARGO_TARGET_DIR"))
    for path in map(Path, DATA["locks"]):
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
        files={p.name:sha(p) for p in lib.iterdir() if p.is_file() and not p.is_symlink()}
        assert len(files)>=2 and all(files[k]==v for k,v in parts.items())
        manifest=sysroot/"lib/rustlib"/("manifest-rust-std-"+target)
        assert manifest.is_file() and all(name in manifest.read_text() for name in files)
        assert ('target_arch="aarch64"' if target.startswith("aa") else 'target_arch="x86_64"') in cfg
        assert ('target_abi="softfloat"' in cfg)==target.endswith("softfloat")
        info["components"][target]=dict(libraries=parts,files=files,cfg=cfg,manifest=sha(manifest))
    assert len({canonical(x["libraries"]) for x in info["components"].values()})==3
    if OS=="darwin":
        assert info["rustc"].startswith("rustc 1.99.1 ")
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
    if OS=="darwin":
        assert work.is_dir() and not any(work.iterdir()) and work.stat().st_mode&0o777==0o700
    else:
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
        acquire(name,urlunsplit(("https","static.crates.io","/crates/"+package+"/"+name,"","")),digest,work/"archives"/name)
    assert {k+".crate":v for k,v in archives.items()} == dict(DATA["public"], **{"pkg-config-0.3.34.crate":DATA["registry"]["pkg-config-0.3.34.crate"]})
    sys.path.insert(0,str(ROOT/"scripts"))
    import published
    assert published.SUMS == DATA["sums"]
    assert sha(ROOT/"scripts/published.py")==DATA["asset_policy"]["reader_sha256"]
    official=assets.acquire(work, DATA, OS, ROOT)
    with assets.local_read(work/"official"):
        baseline=published.published(work)
    assert sha(baseline)==RELEASE["binary"]
    (work/"release").mkdir(mode=0o700)
    baseline.rename(work/"release"/EXE)
    baseline=work/"release"/EXE
    t=time.monotonic()
    temp=Path(os.environ["RUNNER_TEMP"])
    assert not (temp/"core-install").exists()
    # Same remapping and locked installation as scripts/ci.py, plus a Cargo receipt.
    target=temp/"g0-target"
    roots=[Path.home(),Path(os.environ["CARGO_HOME"]),temp,ROOT]
    flags=[f"--remap-path-prefix={p.resolve()}={label}" for p,label in zip(roots,("home","cargo","build","core-s"))]
    child=dict(os.environ,CARGO_TARGET_DIR=str(target))
    if OS=="darwin":
        sysroot=Path(output("rustc","--print","sysroot")).resolve()
        flags.append(f"-Clink-arg=-Wl,-oso_prefix,{sysroot}/")
        lib=sysroot/"lib"
        objcopy=lib/"rustlib"/HOSTS[OS]/"bin"/"rust-objcopy"
        assert (lib/"libLLVM.dylib").is_file() and objcopy.is_file()
        child["DYLD_LIBRARY_PATH"]=str(lib)
        sp.run([objcopy,"--version"],env=child,check=True,stdout=sp.PIPE)
    child["CARGO_ENCODED_RUSTFLAGS"]="\x1f".join(flags)
    build=sp.run(["cargo","install","--locked","--offline","--path","crates/cargo-core",
                  "--root",temp/"core-install","--message-format=json"],
                 env=child,stdout=sp.PIPE,check=True)
    if OS=="darwin":
        assert b"rust-objcopy" not in build.stdout and b"Library not loaded" not in build.stdout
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
    if OS=="darwin":
        sp.run(["codesign","--verify",cli],check=True)
        image=cli.read_bytes()
        assert not any(needle in image for needle in (os.fsencode(sysroot),b"/"+b"Users/",b"/"+b"Volumes/"))
    v=output(cli,"--version")
    assert sha(cli)!=sha(baseline)
    assert v==DATA["version"]
    assert output(baseline,"--version")=="cargo-core 0.8.0 (rules v0.8 default, v0.1, v0.2, v0.3, v0.4, v0.5 and v0.6 opt-in)"
    vsix=work/"bundle/core-s-0.8.0.vsix"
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
    receipt=dict(official=official,product_tree=DATA["source_tree"],sdk=DATA["sdk_files"],packages=DATA["packages"],
                 batch=DATA["batch"],identity=DATA["identity"],slots=DATA["native35"],source=DATA["source"],
                 role={"published":"release/"+EXE,"candidate":"candidate/"+EXE,"debug":"instrumented/"+EXE},
                 owner={"target":binary["target"]["name"],"mode":binary["target"]["kind"],
                        "package":"cargo-core@0.8.0","native":True,"event_count":len(binaries)},
                 archive=RELEASE["archive"], manifest=DATA["sums"],published_version=output(baseline,"--version"),
                 vsix=sha(vsix),instrumented=sha(debug),platform=OS,host=HOSTS[OS],tools=info,inputs=LOCK,binary=sha(cli),baseline=RELEASE["binary"],
                 archives=archives,commit=DATA["commit"],tree=DATA["tree"],files=DATA["files"],
                 version=v,prepare_seconds=round(t-start,3),install_seconds=round(time.monotonic()-t,3))
    save(work/"locks"/(OS+".json"),receipt)
    manifest(work/"locks",OS+".json")
    print("G0",OS,receipt["binary"],flush=True)


def canonical(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def native_slots():
    for name, digest in DATA["windows_probes"]["files"].items():
        assert sha(HERE.parent/"native"/name)==digest
    p=HERE.parent/"native35.json"
    assert sha(p)==DATA["native35"]
    slots=read(p)
    assert [q["id"] for q in slots]==list(range(1,36))
    assert len({q["former"] for q in slots})==len({q["stage"] for q in slots})==35
    assert all(q["action"] in ("keep","retirement","archive","v0.8","v1.0") and q["argv"] and q["require"] for q in slots)
    return slots


def controller(rev):
    def git(*cmd):
        return output("git","-C",str(HERE.parents[2]),*cmd)
    assert git("rev-parse","HEAD")==rev
    assert git("rev-list","--parents","-1",rev).split()==[rev,DATA["commit"]]
    assert not git("--no-optional-locks","status","--porcelain")
    delta=git("diff","--name-only","--no-renames",DATA["commit"],rev).splitlines()
    root=HERE.parents[2]
    expected=[".github/workflows/rc.yml"]+[p.relative_to(root).as_posix() for p in HERE.parent.rglob("*") if p.is_file()]
    assert sorted(delta)==sorted(expected)
    ids={}
    for name in delta:
        file=root/name
        assert file.resolve()==file and git("hash-object","--no-filters",name)==git("rev-parse",rev+":"+name)
        ids[name]=sha(file)
    return {"commit":rev,"tree":git("rev-parse",rev+"^{tree}"),"diff":ids}


def validate(r,os_name):
    assert r["official"]==assets.describe(DATA,os_name)
    assert r["platform"]==os_name and r["host"]==HOSTS[os_name] and r["inputs"]==LOCK
    assert r["commit"]==DATA["commit"] and r["tree"]==DATA["tree"] and r["product_tree"]==DATA["source_tree"]
    assert r["batch"]==DATA["batch"] and r["identity"]==DATA["identity"] and r["slots"]==DATA["native35"]
    assert r["sdk"]==DATA["sdk_files"] and r["manifest"]==DATA["sums"] and r["source"]==DATA["source"]
    assert r["archive"]==DATA["release"][os_name]["archive"] and r["baseline"]==DATA["release"][os_name]["binary"]
    assert r["binary"]!=r["baseline"] and r["version"]==DATA["version"] and r["vsix"]==DATA["vsix"]
    assert r["owner"]==dict(target="cargo-core",mode=["bin"],package="cargo-core@0.8.0",event_count=1,native=True)
    assert r["packages"]==DATA["packages"] and r["files"]==729
    assert set(r["tools"]["components"])==set(DATA["targets"]) and len(r["instrumented"])==64
    assert all(len(v["libraries"])==2 and v["files"] and v["manifest"] for v in r["tools"]["components"].values())
    assert len({canonical(v["libraries"]) for v in r["tools"]["components"].values()})==3
    assert {name+".crate":v for name,v in r["archives"].items()}==dict(DATA["public"],**{"pkg-config-0.3.34.crate":DATA["registry"]["pkg-config-0.3.34.crate"]})


def bind(receipts,run,revision,platform):
    sys.path[:0]=[str(ROOT/"scripts/event_board"),str(ROOT/"scripts")]
    import readiness
    run=str(run)
    assert run.isdecimal() and int(run)>0
    assert DATA["batch"]=="v1.0-rc5" and DATA["identity"]=="v1_0-rc5" and DATA["identity"].replace("_",".")==DATA["batch"]
    native_slots()
    assert DATA["active_hosts"]==["darwin","win32"] and platform in DATA["active_hosts"]
    assert set(receipts)=={platform}
    assert DATA["shared"]==dict(strict_wins=30,delta_p50_ms_max=dict(reuse=-50,published=-25))
    assert len({r["binary"] for r in receipts.values()})==len(receipts)
    pins={}
    for key,host in (("darwin","Darwin"),("win32","Windows")):
        if key not in receipts:
            continue
        r=receipts[key]
        validate(r,key)
        pins[host]=dict(toolchain=canonical(r["tools"]),components={k:canonical(v) for k,v in r["tools"]["components"].items()},
                        candidate=r["binary"],published=r["baseline"],vsix=r["vsix"],sdk=canonical(DATA["sdk"]),
                        deps=canonical([DATA["locks"],DATA["registry"],r["archives"],r["official"]]), policy=canonical([LOCK,DATA["approval"],DATA["native35"],host]))
    recipe=dict(asset_set=canonical({k:v["official"] for k,v in receipts.items()}),batch=DATA["batch"],approval=DATA["approval"],inputs=LOCK,run=run,attempt=1,
                controller=controller(revision),receipts=canonical(receipts),slots=DATA["native35"],stages=DATA["stages"],
                product_tree=DATA["source_tree"],cost=DATA["cost_sha"],published=DATA["sums"],scope=DATA["scope_sha"],
                active_hosts=DATA["active_hosts"],shared=DATA["shared"],
                observation=DATA["observation"],contracts=DATA["contracts"])
    m=dict(batch=DATA["identity"],commit=DATA["commit"],tree=DATA["tree"],hosts=pins,recipe=canonical(recipe),stages=DATA["stages"])
    h=canonical(m)
    assert tuple(m["stages"])==readiness.STAGES
    (host,pin),=pins.items()
    assert set(pin)==readiness.HOST_FIELDS and set(pin["components"])==set(readiness.TARGETS)
    assert pin["published"]==readiness.HOSTS[host][1]!=pin["candidate"]
    assert pin["sdk"]==readiness.sha(readiness.encode(readiness.SDK))
    for digest in [*pin["components"].values(),*(pin[k] for k in readiness.HOST_FIELDS-{"components"})]:
        assert len(digest)==64 and bytes.fromhex(digest).hex()==digest
    return dict(product=DATA["commit"],tree=DATA["tree"],sdk=DATA["sdk_files"],inputs=LOCK,vsix=DATA["vsix"],attempt=1,
                run=run,controller=revision,receipts=receipts,manifest=m,recipe=recipe,joint=h)


def check(lock,work):
    assert os.environ["GITHUB_RUN_ATTEMPT"]=="1"
    assert lock==bind(lock["receipts"],os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"],OS)
    r=lock["receipts"][OS]
    assert assets.verify(work/"official",DATA,OS,ROOT)==r["official"]
    assert r==read(work/"locks"/(OS+".json"))
    assert sha(work/"candidate"/EXE)==r["binary"] and sha(work/"release"/EXE)==r["baseline"]
    assert all(sha(work/"archives"/(k+".crate"))==h for k,h in r["archives"].items())
    assert sha(work/"bundle/core-s-0.8.0.vsix")==r["vsix"]==DATA["vsix"]
    assert sha(work/"instrumented"/EXE)==r["instrumented"]
    assert audit()==r["tools"]


if __name__=="__main__":
    work=Path(sys.argv[2]).resolve()
    if sys.argv[1]=="build":
        prepare(work)
    elif sys.argv[1]=="seal":
        assert len(sys.argv)==3 and os.environ["GITHUB_RUN_ATTEMPT"]=="1"
        folder=work/"locks"
        file=OS+".json"
        assert (folder/"SHA256SUMS").read_text()==sha(folder/file)+"  "+file+"\n"
        lock=bind({OS:read(folder/file)},os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"],OS)
        check(lock,work)
        save(work/"seal"/"seal.json",lock)
        manifest(work/"seal","seal.json")
    else:
        raise ValueError("unknown stage")
