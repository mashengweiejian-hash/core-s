"""Concurrent operations and an edit inside a live check on a disposable project."""
from setting import LEGACY, RULES
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from cache import CLIENT, READ, BODY, BAD, SCALE, FRONT
from differential import Matrix,save

def main(dest):
    if not __debug__:
        raise RuntimeError("assertions required")
    with tempfile.TemporaryDirectory(prefix="txn-") as tmp:
        r=Matrix(Path(tmp).resolve(),True)
        r.write(FRONT,CLIENT)
        baseline=r.invoke(["check"],0)
        start=baseline["snapshot"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            cmds=[["check"],["query",READ],["impact",READ]]*2
            tasks=[pool.submit(r.invoke,c,0,["--snapshot",start]) for c in cmds]
            hot=[t.result() for t in tasks]
        assert all(x["status"]=="PASS" and x["snapshot"]==start and x["cache"]["read"]=="same"
                   and not x["cache"]["executed"] and len(x["cache"]["reused"])==4 for x in hot)
        # Hold Cargo after the checker has consumed the old generation,
        # then change the provider before allowing Cargo to finish.
        with (r.work/"target/debug/.cargo-lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            proc=subprocess.Popen([r.binary,"query",READ,*RULES, "--json","--snapshot",start,"--stats"],
                                  cwd=r.demo,env=r.env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            end=time.monotonic()+30
            while json.loads(r.state.read_bytes()).get("status")!="pending":
                if time.monotonic()>end or proc.poll() is not None:
                    raise RuntimeError("did not observe transaction barrier")
                time.sleep(.002)
            r.write(SCALE,BAD)
            fcntl.flock(lock,fcntl.LOCK_UN)
        stdout,stderr=proc.communicate(timeout=120)
        obj=json.loads(stdout)
        assert proc.returncode==2 and obj["status"]=="STALE" and "result" not in obj and "cache" not in obj,obj
        assert json.loads(r.state.read_bytes())["status"]=="pending"
        fresh=r.invoke(["impact",READ],1)
        assert fresh["cache"]["read"]=="interrupted" and not fresh["cache"]["reused"] and "result" not in fresh
        assert any(d["code"]=="ALLOC" for d in fresh["diagnostics"])
        r.write(SCALE,BODY)
        restored=r.invoke(["query",READ],0)
        assert restored["snapshot"]==start and restored["cache"]["read"]=="revoked" and not restored["cache"]["reused"]
        assert restored["result"]["evidence"]=="verified"
        save(dest.parent,dest.name,dict(binary=r.digest,baseline=baseline,concurrent=hot,during=obj,
                                       after=fresh,restored=restored))
        print("6 concurrent operations, mid-check edit, revoked lookup and clean recovery passed")
if __name__=="__main__":
    main(Path(sys.argv[1]))
