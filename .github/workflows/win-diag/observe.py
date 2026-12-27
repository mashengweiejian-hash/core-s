"""Single Windows observation on two public fixtures. Never install into the user's PATH."""
from pathlib import Path
import hashlib
import io
import json
import os
import re
import subprocess as sp
import sys
import tarfile
import tempfile
import time
import traceback

from probe import instrument

ROOT = Path.cwd().resolve()
TMP = Path(os.environ["RUNNER_TEMP"]).resolve()
DEST = TMP / "profile7"
BASE = "de159ffdde23a691f94d8e53318dfc20149e0827"
TREE = "056112b7172b43303f468d007c3ba1d7c5b2a1a1"
sys.path.insert(0, str(ROOT / "scripts"))
import m2_bench as bench
import m2_measure as measure
import m2_ci
from m2_measure import EXE, HOST, RULE, RELEASE, tools, sha, output, require

ORIGINAL = measure.breakdown
POS = "setup"
PINS = {
    "m2_bench": "111e259ddc28814176221f06cf579ab37f65bf381855a116564c13af0ac1fa04",
    "m2_measure": "a8ce76ddf353904f932f5f0b9dedb6f23ac8eecb284f5760608c33466d7331eb",
    "m2_ci": "307c82b144dabc05349cfbc8b61f4c80a2921f5ac5b0445a5521d4638832e771",
    "session_client": "284a5218166a6a6b020b43529ec61aa71846cba4a2491984faae5cc8241e0957",
}


def gate():
    assert __debug__ and sys.platform == "win32" and HOST == "x86_64-pc-windows-msvc"
    env = os.environ
    assert env["CORE_HOST"] == "github-hosted" and env["GITHUB_RUN_ATTEMPT"] == "1"
    assert env["GITHUB_REPOSITORY"] == "mashengweiejian-hash/core-s"
    assert env["GITHUB_REF"] == "refs/heads/dev/v0.7-rc1-win-diag" and env["GITHUB_EVENT_NAME"] == "push"
    assert output("git", "rev-parse", "HEAD") == env["GITHUB_SHA"]
    assert output("git", "rev-parse", "HEAD^") == BASE
    assert output("git", "rev-parse", BASE+"^{tree}") == TREE
    assert output("git", "diff", "--name-only", "--no-renames", BASE, "HEAD").splitlines() == [
        ".github/workflows/ci.yml", ".github/workflows/win-diag/observe.py",
        ".github/workflows/win-diag/probe.py"]
    assert not output("git", "status", "--porcelain")
    assert all(sha(ROOT/"scripts"/(name+".py")) == pin for name,pin in PINS.items())


def build():
    # Export only the parent. No Rust file or instrumentation is generated in the checkout.
    source = TMP / "d7"
    source.mkdir()
    data = sp.check_output(["git","archive","--format=tar",BASE])
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        assert all(m.isfile() or m.isdir() for m in tar)
        tar.extractall(source, filter="data")
    assert all((source/p).read_bytes() == (ROOT/p).read_bytes() for p in
               ["Cargo.lock","Cargo.toml","docs/v0.7/GATES.md","docs/v0.6/cost/frozen.json"])
    changes = instrument(source)
    assert len(changes) == 8
    for name, (prev, new) in changes.items():
        assert sha(ROOT/name) == prev != new and sha(source/name) == new
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(TMP / "d7-build")
    home = Path.home()
    roots = [home,Path(os.environ["CARGO_HOME"]),TMP,source]
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(
        f"--remap-path-prefix={p.resolve()}={label}" for p,label in zip(roots,("home","cargo","build","core-s")))
    install = TMP / "d7-bin"
    cmd = ["cargo","install","--locked","--offline","--path","crates/cargo-core",
           "--root",str(install),"--message-format=json"]
    output_bytes = sp.run(cmd,cwd=source,env=env,stdout=sp.PIPE,timeout=360)
    events = [json.loads(line) for line in output_bytes.stdout.splitlines() if line.startswith(b"{")]
    if output_bytes.returncode:
        for e in events:
            if e.get("reason") == "compiler-message" and e["message"]["level"] == "error":
                msg = e["message"]
                print((msg["code"] or {}).get("code"), [s["line_start"] for s in msg["spans"]])
        raise RuntimeError("diagnostic compilation")
    artifact, = [e for e in events if e.get("reason") == "compiler-artifact"
                 and e["target"]["name"] == "cargo-core" and "bin" in e["target"]["kind"] and e.get("executable")]
    assert Path(artifact["target"]["src_path"]).resolve() == source / "crates/cargo-core/src/main.rs"
    binary = install / "bin" / EXE
    assert Path(artifact["executable"]).resolve().is_relative_to((TMP / "d7-build").resolve())
    assert binary.is_file() and sha(binary) != RELEASE
    return binary,changes


def detailed(data, wall, service):
    # Keep legacy totals untouched. The additional additive view moves only the
    # wrapper from cargo_check and the speculative lease from revalidation.
    row = ORIGINAL(data, wall, service)
    old = row["exclusive_ns"]
    items = data["detail"]
    n = {key:value[0] for key,value in items.items()}
    counts = {key:value[1] for key,value in items.items()}
    assert all(type(x) is int and x >= 0 for x in n.values())
    for key in ("snapshot_initial","snapshot_final","prior_read","pending_sync_all","pending_rename",
                "commit_sync_all","commit_rename","engine","binding","preview","wrapper_create",
                "wrapper_write","wrapper_close","wrapper_reread","wrapper_cleanup","cargo_process",
                "artifact_validation","publication_and_unlock"):
        require(counts[key] == 1, "trace coverage "+key)
    assert counts.get("pins",0) == int(service)
    assert counts["metadata_process"] == row["calls"]["metadata"]
    total = lambda prefix:sum(t for k,t in n.items() if k.startswith(prefix))
    wrapper = total("wrapper_")
    quick = n.get("lease_fast",0)
    snap = total("snapshot_") + n.get("pins",0)
    engine = n["engine"] + n["binding"] + n["preview"]
    pending,commit = total("pending_"),total("commit_")
    residual = old["worker_other"] - snap - engine - pending - commit
    remainder = residual - n.get("lease_open",0) - n["prior_read"] - n["publication_and_unlock"]
    flat = dict(metadata=old["metadata"], tools=old["tools"], cli=old["cli"],
                revalidate_net=old["revalidate"] - quick, cargo_check_net=old["cargo_check"] - wrapper,
                wrapper_io=wrapper, snapshot_hash=snap, parse_bind_prove=engine, cache_pending_sync=pending,
                cache_commit_sync=commit, lock_and_misc=residual + quick,
                worker_launch_ipc_exit=old.get("worker_launch_ipc_exit",0), outer=old["outer"])
    n["unclassified_worker"] = remainder
    n["metadata_other"] = old["metadata"] - n["metadata_process"]
    n["check_other"] = flat["cargo_check_net"] - n["cargo_process"] - n["artifact_validation"]
    assert all(v >= 0 for v in [*flat.values(),*n.values()]) and sum(flat.values()) == wall
    row.update(parts_ns=flat,detail_ns=n,invocations=counts)
    return row


def main():
    global POS
    gate()
    for k in ("CARGO_TARGET_DIR","CORE_SESSION_TEST_BARRIER","CORE_S_MEASURE","CORE_S_REUSE","RUSTC_WRAPPER",
              "RUSTC_WORKSPACE_WRAPPER","CARGO_BUILD_TARGET","CARGO_BUILD_RUSTC","RUSTFLAGS","CARGO_ENCODED_RUSTFLAGS"):
        os.environ.pop(k,None)
    os.environ.update(RUSTUP_TOOLCHAIN="stable", CARGO_HOME=str(TMP/"core-cargo"),
                      RUSTUP_HOME=output("rustup","show","home"))
    pins = measure.preflight()
    paths = tools()
    assert paths["rustc"].parents[1].name == "stable-" + HOST
    assert (paths["rustc"].parents[1]/"lib/rustlib/multirust-channel-manifest.toml").is_file()
    release = m2_ci.official()
    POS = "dependencies"
    for cwd in (ROOT,ROOT/"examples/starter"):
        sp.run(["cargo","fetch","--locked"],cwd=cwd,timeout=100,check=True)
    os.environ["CARGO_NET_OFFLINE"] = "true"
    POS = "diagnostic-copy"
    candidate,changed = build()
    gate()
    os.environ.update(CARGO=str(paths["cargo"]),RUSTC=str(paths["rustc"]),RUSTUP_HOME=str(paths["rustc"].parents[3]))
    assert tools() == paths
    POS = "binding"
    args = type("Files", (), dict(candidate=candidate,release=release))
    measure.breakdown = detailed
    probe = {k:hashlib.sha256(sp.check_output([paths[t],*opts],timeout=35)).hexdigest()
             for k,t,opts in (("compiler","rustc",["-vV"]),("cargo","cargo",["-Vv"]),
                              ("cfg","rustc",["--print","cfg","--target",HOST]))}
    with tempfile.TemporaryDirectory(prefix="c7-") as tmp:
        folder = Path(tmp).resolve()
        binaries = bench.pin(folder,args)
        identity = dict(diagnostic=True, product=BASE,tree=TREE,host=HOST,rule=RULE, scripts=PINS,
                        run=os.environ["GITHUB_RUN_ID"],attempt=1,controller=os.environ["GITHUB_SHA"],
                        tool_versions={n:output(p,"-V").split()[1] for n,p in paths.items()},
                        binaries={n:h for n,(_,h) in binaries.items()},frozen=measure.LOCK_SHA,
                        bound=True,tool_sha256={k:sha(p) for k,p in paths.items()},
                        archive=m2_ci.ARCHIVES[HOST], probes=probe, diagnostic_only=changed,
                        order={c:bench.orders(c,40) for c in bench.CASES},groups=bench.GROUPS)
        bench.dump(DEST/"identity.json",identity)
        result = {}
        with (DEST/"raw.jsonl").open("x",encoding="utf8",newline="\n") as stream:
            exp = bench.Experiment(stream,pins,binaries,paths)
            for name in bench.CASES:
                POS = "ablation-"+name
                exp.ablate(folder,name)
                assert all(exp.binding[k] == v for k,v in probe.items())
            for group in bench.GROUPS:
                for name in bench.CASES:
                    POS = group+"-"+name
                    cell = exp.pairs(folder,name,group,identity["order"][name])
                    assert len(cell["pairs"]) == 40
                    for pair in cell["pairs"]:
                        for side in "AB":
                            row = pair[side]
                            assert ("detail_ns" in row) == (side != "A" or group != "published")
                            if side=="B":
                                assert row["calls"] == dict(tools=0,cli=0,metadata=2,check=1)
                    bench.dump(DEST/(POS+".json"),cell)
                    result[POS] = {k:cell[k] for k in ("A","B","b_faster")}
                    print(POS,cell["B"]["p50_ns"],cell["B"]["p95_ns"],flush=True)
            assert exp.count == 722
        assert all(sha(p)==digest for p,digest in binaries.values()) and tools()==paths and measure.preflight()==pins
        assert all(sha(paths[k])==v for k,v in identity["tool_sha256"].items())
        gate()
        bench.dump(DEST/"complete.json",dict(checks=exp.count,pairs=160,summary=result,raw_sha256=sha(DEST/"raw.jsonl")))


if __name__ == "__main__":
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and sys.platform=="win32"
    DEST.mkdir()
    try:
        main()
    except BaseException as error:
        info = dict(stage=POS,error=type(error).__name__,frames=[
            [Path(f.filename).name,f.lineno] for f in traceback.extract_tb(error.__traceback__)])
        detail = str(error)
        if re.fullmatch(r"[A-Za-z0-9_., ()-]{1,100}",detail):
            info["reason"]=detail
        bench.dump(DEST/"failure.json",info)
        print(json.dumps(info),flush=True)
        raise SystemExit(1) from None
    finally:
        members = sorted(DEST.iterdir())
        with (DEST/"SHA256SUMS").open("x",encoding="ascii",newline="\n") as f:
            for p in members:
                assert p.is_file() and p.suffix in (".json",".jsonl")
                f.write(sha(p)+"  "+p.name+"\n")
