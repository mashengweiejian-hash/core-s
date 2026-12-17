"""Run independent L1 cases. Never build or replace the checker."""
from setting import LEGACY, RULES
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

from replay import ROOT, SCHEMA, validate

def stamp():
    return datetime.now(timezone.utc).isoformat()

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def during(binary):
    stat=binary.stat()
    return sha(binary),stat.st_ino,stat.st_size,stat.st_mtime_ns

def save(path,record):
    path.write_text(json.dumps(record,ensure_ascii=False,indent=2)+"\n")

def stage(d):
    # Install only the two source dependencies for the transparent macro.
    for sub in ["crates/core-contracts","crates/core-spec",".cargo"]:
        shutil.copytree(ROOT/sub,d/sub)
    (d/"vendor").symlink_to(ROOT/"vendor",target_is_directory=True)
    shutil.copy2(ROOT/"Cargo.toml",d/"Cargo.toml")
    (d/"home").mkdir()
    return dict(os.environ, CARGO_HOME=str(d/"home"), CARGO_TARGET_DIR=str(d/"target"),
                CARGO_NET_OFFLINE="true")

def run(binary,suite,output,expected_hash=None,seal=None):
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    folder=ROOT/"validation"/suite
    cases=json.loads((folder/"oracle.json").read_text())
    initial=during(binary)
    if expected_hash is not None:
        assert initial[0]==expected_hash
    if suite not in ("controls","arithmetic"):
        assert len(cases)=={"history":32,"blind-a":8,"blind-b":8,"fresh-a":12,"fresh-b":12}[suite]
        for pair in {c["pair"] for c in cases}:
            group=[c["expect"] for c in cases if c["pair"]==pair]
            assert len(group)==2 and group.count("PASS")==1 and "UNKNOWN" not in group
    assert len(set(c["file"] for c in cases))==len(cases)
    records=[]
    failures=[]
    output.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(prefix="l1-"+suite+"-") as tmp:
        d=Path(tmp).resolve()
        env=stage(d)
        project=d/"business"
        (project/"src").mkdir(parents=True)
        (project/"Cargo.toml").write_text('''[workspace]
[package]
name = "business"
edition = "2021"
version = "0.1.0"

[dependencies]
core-contracts = { path = "../crates/core-contracts" }
''')
        source=project/"src/lib.rs"
        source.touch()
        subprocess.run(["cargo","generate-lockfile","--offline"],cwd=project,env=env,check=True)
        for c in cases:
            source.write_bytes((folder/c["file"]).read_bytes())
            assert during(binary)==initial
            before=stamp()
            proc=subprocess.run([binary,"check",*RULES, "--json"],cwd=project,env=env,timeout=120,
                                text=True,capture_output=True)
            after=stamp()
            assert during(binary)==initial
            obj=json.loads(proc.stdout)
            validate(obj,SCHEMA)
            assert str(tmp) not in proc.stdout
            issues=[i for i in obj["diagnostics"] if i["severity"]!="warning"]
            obj["diagnostics"]=issues
            code=c["expect"]
            if not LEGACY and suite=="controls" and c["file"] in ("unknown-std.rs","loop.rs"): code="PASS"
            outcome,rc={"PASS":("PASS",0),"UNKNOWN":("UNKNOWN",2)}.get(code,("REJECT",1))
            ok=proc.returncode==rc and obj["status"]==outcome and all(i["source"]=="core" for i in issues)
            if rc==0:
                ok=ok and not issues and obj["coverage"]["checked"]>0
            else:
                ok=ok and any(i["code"]==code
                    and (not c.get("reason") or i["reason"]==c["reason"])
                    and (not c.get("trace") or any(c["trace"] in x for x in i["path"]))
                    for i in issues)
            if not ok:
                failures.append(c["file"])
                print("MISMATCH",c["file"],code,proc.returncode,str(issues)[:800],flush=True)
            records.append(dict(case=c["file"],expected=code,ok=ok,exit=proc.returncode,
                input_sha256=sha(source),binary_sha256=initial[0],start=before,end=after,
                warning_count=len(json.loads(proc.stdout)["diagnostics"])-len(issues),
                response=obj))
        if not failures and seal is not None:
            assert suite=="blind-b" and during(binary)==initial
            seal(initial,records)
        save(output/(suite+".json"),records)
        print(suite,len(records)-len(failures),"/",len(records),"verified",initial[0],flush=True)
        if failures:
            raise SystemExit(1)

if __name__=="__main__":
    binary=ROOT/"bin/cargo-core"
    lock=json.loads((ROOT/"results/seal.json").read_text())
    dest=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/"target/replayed"
    if dest.resolve()==(ROOT/"results").resolve():
        sys.exit("Choose a new results directory")
    for suite in lock["replay_order"]:
        run(binary,suite,dest,lock["sha256"])
