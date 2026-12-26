"""Run both public matrices twice after the full core-engine tests."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

doc = {}
for i in range(2):
    subprocess.run(["cargo", "test", "--frozen", "-p", "core-engine",
                    "--test", "contracts"], check=True)
    hashes = {}
    for version, cases, rows in [("v0.5", 36, 72), ("v0.6", 127, 199)]:
        for ext in ("md", "json"):
            name = "capabilities." + ext
            frozen = Path("docs", version, name)
            data = (Path("target/capabilities", "." if version == "v0.5" else version, name)).read_bytes()
            assert data == frozen.read_bytes(), frozen
            hashes[frozen.as_posix()] = hashlib.sha256(data).hexdigest()
            if ext == "json":
                matrix = json.loads(data)
                assert matrix["cases"] == cases
                assert matrix["evaluations"] == len(matrix["rows"]) == rows
                assert matrix["failed"] == matrix["skipped"] == 0
                print(i + 1, version, cases, rows, "byte-identical")
    doc[str(i)] = hashes
assert doc["0"] == doc["1"]
Path("receipts").mkdir()
Path("receipts/gates.json").write_text(json.dumps(dict(host=sys.platform, matrices=doc), indent=2))
