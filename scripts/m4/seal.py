"""Pre-opening native build only. No path from test worker to this module."""
from base import *
import io
import zipfile
from e2e import Trial
import package_check


def baseline(key):
    ref=load(REG)["controls"][key]["commit"]
    source=HOME/("src-"+key)
    data=subprocess.check_output(["git","archive","--format=zip",ref],cwd=ROOT)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(source)
    assert hashfile(source/"Cargo.lock")==load(REG)["base"]["lock"]
    prefix=HOME/key
    subprocess.run(["cargo","install","--offline","--locked","--path","crates/cargo-core",
                    "--root",prefix],env=cargo_env(source),cwd=source,check=True)
    cli=prefix/"bin"/EXE
    folder=HOME/("try-"+key)
    t=Trial(folder,"starter")
    t.cargo("check","--workspace","--frozen")
    selected=[] if key=="v0.2.1" else ["--rules","v0.2"]
    data,rc,ms=run(key,[cli,"check","--json","--stats",*selected],t.work,t.env,ok=(0,1,2,3))
    doc=json.loads(data)
    if ARM=="windows" and key=="v0.2.1":
        assert rc!=0 and doc["status"]!="PASS",doc["status"]
        check,exitcode,spent=run("windows-published-cold",[cli,"check","--cold","--json","--stats"],
                                  t.work,t.env,ok=(1,2,3))
        save(OUT/"windows-published-cold.json",dict(rc=exitcode,ms=spent,doc=json.loads(check)))
    else:
        assert rc==0 and doc["status"]=="PASS"
    result=dict(commit=ref,exe=hashfile(cli),status=doc["status"],rc=rc,ms=ms,
                reasons=[d.get("reason") for d in doc["diagnostics"]])
    save(OUT/(key+".json"),result)
    shutil.rmtree(source)
    shutil.rmtree(folder)
    return result


def package_once():
    # Verify the four library archives as usual. Only build the executable
    # from its unpacked archive in the locked release installation below.
    orig=subprocess.run
    calls=[]
    def tracked(args,*a,**kw):
        if args[0]=="cargo":
            if args[1:4]==["package","-p","cargo-core"]:
                args=[*args,"--no-verify"]
            calls.append(list(map(str,args)))
        return orig(args,*a,**kw)
    base=HOME/"pack"
    base.mkdir()
    try:
        subprocess.run=tracked
        package_check.check(base)
    finally:
        subprocess.run=orig
        save(OUT/"package-commands.json",calls)
    assert sum(a[1]=="install" for a in calls)==1
    assert len(list((base/"build/package").glob("*.crate")))==5
    packages={p.name:hashfile(p) for p in (base/"build/package").glob("*.crate")}
    for path in (base/"build",base/"consumer-target"):
        shutil.rmtree(path)
    return packages


def main():
    assert os.environ.get("GITHUB_RUN_ATTEMPT","1")=="1"
    assert not (HERE/"open.json").exists()
    HOME.mkdir(exist_ok=False)
    OUT.mkdir()
    start=anchors()
    rust=output("rustc","-Vv")
    assert "host: "+HOST[ARM] in rust
    event("preflight",arm=ARM)
    subprocess.run([sys.executable,"-B","scripts/ci.py","lint"],cwd=ROOT,env=cargo_env(HOME),check=True)
    subprocess.run(["rustfmt","--edition","2021","--check","scripts/m2b/top_up.rs",
                    "scripts/m2c/net.rs","scripts/m2c/separator.rs","scripts/m3/observe.rs"],cwd=ROOT,check=True)
    shutil.rmtree(HOME/"target")
    controls={"v0.2.1":baseline("v0.2.1")}
    if ARM=="windows":
        controls["362fda9"]=baseline("362fda9")
    packages=package_once()
    assert anchors()==start
    LOCK.mkdir()
    shutil.copy2(BIN,LOCK/EXE)
    assert hashfile(BIN)==hashfile(LOCK/EXE)
    receipt=dict(arm=ARM,host=HOST[ARM],cargo=output("cargo","-V"),rustc=rust,
                 platform=sys.platform,python=sys.version,anchors=start,packages=packages,
                 version=output(str(BIN),"--version"),exe=hashfile(BIN),baseline=hashfile(OLD),
                 controls=controls,sealed=now(),run=os.getenv("GITHUB_RUN_ID","local"))
    save(LOCK/"receipt.json",receipt)
    save(OUT/"receipt.json",receipt)
    event("LOCK",arm=ARM,exe=receipt["exe"],receipt=hashfile(LOCK/"receipt.json"))


if __name__=="__main__":
    main()
