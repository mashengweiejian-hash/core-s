"""Only read metadata for this run. Never start another workflow."""
import json
import sys
import os
import time
import urllib.request
import urllib.error

from urllib.parse import urlsplit
api=os.environ["GITHUB_API_URL"]
assert urlsplit(api)==("https","api.github.com","","","")
repo=os.environ["GITHUB_REPOSITORY"]
run=os.environ["GITHUB_RUN_ID"]
assert repo=="mashengweiejian-hash/core-s" and run.isdecimal()
assert os.environ["GITHUB_RUN_ATTEMPT"]=="1"
# Only the one run-scoped lock acknowledgement is admitted. No scoring before it.
if sys.argv[1]=="admit":
    import hashlib
    from pathlib import Path
    raw=Path("work/seal/seal.json").read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    lock=json.loads(raw)
    head=os.environ["GITHUB_SHA"]
    assert lock["run"]==run and lock["controller"]==head and lock["attempt"]==1
    for host in ("Linux","Windows"):
        p=Path("joint")/("seal-"+host)
        assert (p/"seal.json").read_bytes()==raw
        assert (p/"SHA256SUMS").read_bytes()==(digest+"  seal.json"+chr(10)).encode()
    endpoint=f"{api}/repos/{repo}/commits/{head}/statuses"
    q=urllib.request.Request(endpoint,headers={"Accept":"application/vnd.github+json",
                             "Authorization":"Bearer "+os.environ["GH_TOKEN"],"Cache-Control":"no-cache"})
    expires=time.monotonic()+1800
    while time.monotonic()<expires:
        with urllib.request.urlopen(q,timeout=18) as response:
            match=[row for row in json.load(response) if row["context"]=="core-s/joint-lock/"+run]
        if match:
            receipt,=match
            assert receipt["state"]=="success"
            assert receipt["creator"]["login"].lower()==os.environ["GITHUB_ACTOR"].lower()
            key,stamp=receipt["description"].split()
            assert key==digest and stamp.isdecimal()
            delay=int(stamp)-time.time()
            assert 0<delay<=60
            time.sleep(delay)
            print("joint lock",digest,stamp,flush=True)
            sys.exit(0)
        time.sleep(3)
    raise SystemExit("missing local seal acknowledgement")
request=urllib.request.Request(
    f"{api}/repos/{repo}/actions/runs/{run}/artifacts",
    headers={"Accept":"application/vnd.github+json","Authorization":"Bearer "+os.environ["GH_TOKEN"]})
end=time.monotonic()+1800
while time.monotonic()<end:
    try:
        with urllib.request.urlopen(request,timeout=20) as response:
            names=[v["name"] for v in json.load(response)["artifacts"] if not v["expired"]]
        if all(names.count(sys.argv[1]+"-"+name)==1 for name in ["Windows","Linux"]):
            break
    except urllib.error.HTTPError as e:
        if e.code in (401,403,404):
            raise
    except (TimeoutError,urllib.error.URLError):
        pass
    time.sleep(10)
else:
    raise SystemExit("incomplete joint lock")
