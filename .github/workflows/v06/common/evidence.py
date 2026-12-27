"""Export structured public observations only. Keep logs and executable contents off the artifact."""
from pathlib import Path
import hashlib
import shutil
import sys

assert __debug__ and sys.platform in ("win32","linux")
root=Path("observations")
dest=Path("proof")
dest.mkdir()
for pattern in (
    "*.json","events.jsonl","p3/receipt.json","p3/results.csv","matrix/*/capabilities.*","matrix/*/v0.6/capabilities.*",
    "public/result.json","public/projection.json","public/*/rows.json",
    "native/*.json","native/*.jsonl","native/bundle.sha256","cost/*.json","cost/samples.jsonl",
    "legacy/*.json","legacy/g2-*/*.jsonl","legacy/g2-*/complete.json",
):
    for path in root.glob(pattern):
        assert path.is_file() and not path.is_symlink()
        copy=dest/path.relative_to(root)
        copy.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,copy)
for path in Path("work/locks").glob("*.json"):
    shutil.copyfile(path,dest/path.name)
with (dest/"raw.sha256").open("xb") as f:
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            f.write((hashlib.sha256(path.read_bytes()).hexdigest()+"  "+path.relative_to(root).as_posix()+"\n").encode())
files=sorted(p for p in dest.rglob("*") if p.is_file())
with (dest/"SHA256SUMS").open("xb") as f:
    for p in files:
        f.write((hashlib.sha256(p.read_bytes()).hexdigest()+"  "+p.relative_to(dest).as_posix()+"\n").encode())
print(len(files),hashlib.sha256((dest/"SHA256SUMS").read_bytes()).hexdigest())
