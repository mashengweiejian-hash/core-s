"""Export only structured receipts and restricted-format fault markers from hosted jobs."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from diagnostics import public

def main():
    public()
    root=Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    out=root/"proof"
    out.mkdir(mode=0o700)
    src=root/"isolated/observations"
    def copy(name,raw):
        dst=out/name
        assert dst.resolve().is_relative_to(out)
        dst.parent.mkdir(exist_ok=True,parents=True)
        with dst.open("xb") as f:
            f.write(raw)
    copy("export.json",json.dumps(dict(run=os.environ["GITHUB_RUN_ID"],attempt=1,
            head=os.environ["GITHUB_SHA"],platform=sys.platform,admitted=(src/"START").exists())).encode())
    if os.environ["NATIVE_STATUS"]!="success" and not (src/"STOP").exists():
        phase="suite" if (src/"START").exists() else "preflight"
        copy("STOP",json.dumps(dict(phase=phase,status=os.environ["NATIVE_STATUS"])).encode())
    fault=root/"work/official-error.json"
    if fault.is_file():
        msg=json.loads(fault.read_bytes())
        assert set(msg)=={"asset","category","http_status","attempt"} and msg["attempt"]==1
        assert msg["asset"] in {"manifest","native","source","seal"}
        assert re.fullmatch("[a-z-]{1,24}",msg["category"])
        assert msg["http_status"] is None or 100<=msg["http_status"]<=599
        copy("official-error.json",json.dumps(msg,sort_keys=True).encode())
    allowed={"START","STOP","events.jsonl","result.json","HOLD.json","lock.json","quiet.jsonl",
             "board10.json","channel.json","bare.json"}
    folders={"exits","watch","observation","native","cost","g5"}
    if src.exists():
        for p in src.rglob("*"):
            path=p.relative_to(src)
            if not p.is_file():
                continue
            key=path.as_posix()
            if not (key in allowed or path.parts[0] in folders and p.suffix in (".json",".jsonl")):
                continue
            assert not p.is_symlink() and p.resolve()==p and re.fullmatch(r"[-a-zA-Z0-9_./]+",key)
            raw=p.read_bytes()
            assert not re.search(rb"(?i)(?:bearer[ \t]+[A-Za-z0-9_.~-]{8}|gh[pousr]_[a-z0-9]{24}|[?&][a-z_]+=.{28})",raw)
            copy(key,raw)
        for p in (src/"logs").glob("*.log"):
            data=p.read_bytes()
            frames=[(a.decode("ascii","replace"),int(n)) for a,n in re.findall(rb'File ".*?([^/\\"]+\.py)", line (\d+)',data)]
            summary=dict(log_sha256=hashlib.sha256(data).hexdigest(),bytes=len(data),frames=frames[-12:])
            copy("logs/"+p.stem+".json",json.dumps(summary).encode())
    lines=[hashlib.sha256(p.read_bytes()).hexdigest()+"  "+p.relative_to(out).as_posix()+"\n" for p in sorted(out.rglob("*")) if p.is_file()]
    copy("SHA256SUMS","".join(lines).encode())
    print("sealed public records",len(lines))

if __name__=="__main__":
    main()
