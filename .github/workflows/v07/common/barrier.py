"""Only read metadata for this run. Never start another workflow."""
import json
import sys
import os
import time
import urllib.request
import urllib.error

repo=os.environ["GITHUB_REPOSITORY"]
run=os.environ["GITHUB_RUN_ID"]
assert repo=="mashengweiejian-hash/core-s" and run.isdecimal()
assert os.environ["GITHUB_RUN_ATTEMPT"]=="1"
request=urllib.request.Request(
    f"https://api.github.com/repos/{repo}/actions/runs/{run}/artifacts",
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
