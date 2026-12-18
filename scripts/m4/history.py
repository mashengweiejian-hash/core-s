"""Locked-run checks. No build of the product or dependency on the release workspace target."""
from base import *
import compare
import ledger
from concurrent.futures import ThreadPoolExecutor


def suite(key,script,*args,folder=OUT):
    alive()
    check_bin()
    event("suite",key=key)
    command=[sys.executable,"-Bu","scripts/"+script+".py",*args]
    path=folder/(key+".log")
    with path.open("xb") as f:
        subprocess.run(command,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=3700)
    check_bin()
    event("suite_pass",key=key,sha256=hashfile(path))


def unix():
    root=OUT/"history"
    root.mkdir()
    ref=load(HERE/"history.json")
    def version(v):
        receipt=check_bin()
        try:
            suite(v,"regress","--rules",v,"--binary",BIN,"--save",root/v,folder=root)
            a,b=compare.load(root,v,receipt["exe"])
            primary={k:h for h,k in ref["rows" if ARM=="mac" else "portable"][v]}
            assert set(primary)==set(a)|set(b)
            different=[]
            for k,d in (a|b).items():
                full=compare.tag(d)
                portable=compare.tag(compare.portable(d))
                if primary[k]!=(full if ARM=="mac" else portable):
                    different.append(k)
                line("g2-"+v,dict(case=k,auxiliary=k in b,expected=primary[k],
                                   digest=full,portable=portable,same=k not in different))
            assert not different,(v,different)
            event("G2 identical",version=v,n=len(a),extra=len(b))
        except BaseException:
            (HOME/"STOP").touch()
            raise
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(version,("v0.1","v0.2","v0.3")))
    actual=ledger.get(root)
    assert actual==ref["distributions"]
    save(OUT/"distribution.json",actual)


def execute():
    # All ordinary package, SDK and product compilation finished before opening.
    # The remaining rustc invocations are the public observers and fixture builds.
    for name in ("sdk","rules","native","m2a","m2b","top_up","m2c","slices","m3"):
        evidence=["--evidence",OUT/(name+".json")] if name in ("top_up","slices","m3") else []
        suite(name,"check_"+name,*evidence)
    suite("demos","ci","demos")
    assert (OUT/"demos.log").read_text(encoding="utf8").count("replay BOUNDED_PASS")==8
    if ARM!="windows":
        unix()
