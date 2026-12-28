"""One timed cold observation per target. Never contributes to v0.6 cost results."""
from pathlib import Path
import hashlib
import sys
import tempfile
import time
from freeze import DATA, save, sha
sys.path.insert(0,str(Path.cwd()/"scripts"))
from g4.fixture import Queue

def main():
    output,binary=sys.argv[1:]
    rows=[]
    for triple in DATA["targets"]:
        with tempfile.TemporaryDirectory(prefix="obs-") as tmp:
            q=Queue(Path(tmp).resolve(strict=True))
            assert sha(q.cli)==binary
            q.review()
            source=sha(q.src)
            t=time.perf_counter_ns()
            doc=q.cold(triple)
            duration=time.perf_counter_ns()-t
            assert doc["strict_exit_code"]==2 and doc["status"]=="CONDITIONAL"
            assert doc["rules"]=="v0.8" and doc["platform"]["triple"]==triple
            assert not doc["l2"]["executed"] and sha(q.cli)==binary and sha(q.src)==source
            rows.append(dict(target=triple,input_sha256=source,elapsed_ns=duration,snapshot=doc["snapshot"],status=doc["status"]))
    save(Path(output),dict(scored=False,kind="cold",rules="v0.8",binary=binary,records=rows))

if __name__=="__main__":
    main()