"""A synthetic failing public child, without invoking a release gate."""
import json
import os
from pathlib import Path
import subprocess
import sys

from diagnostics import public
from public_step import nested

public()
root = Path(os.environ["GITHUB_WORKSPACE"])
obs = root/"observations"
logs = obs/"logs"
logs.mkdir(parents=True)
dest = root/"diagnostics"
hold = obs/"HOLD.json"
source = "crates/example/src/lib.rs:178:32"
msg = f"error: diagnostic transport test\n  --> {source}\n    |\n178 |     example();\n"
(logs/"clippy.log").write_bytes(msg.encode())
hold.write_text(json.dumps({"phase":"clippy"}))
env = dict(os.environ, PROBE_SECRET="fake-value-1234567890")
cmd = """import os,sys
print(os.environ['GITHUB_WORKSPACE'], os.environ['PROBE_SECRET'])
print('https://example.invalid/path?sig=fake-signature')
print('::warning::synthetic')
sys.exit(101)"""
p = subprocess.run([sys.executable, "-Bu", Path(__file__).with_name("public_step.py"), "suite",
                    sys.executable, "-c", cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
assert p.returncode == 101
assert (dest/"clippy.log").read_bytes()==msg.encode()
text = p.stdout.decode().replace("\r\n","\n")
outer = (dest/"suite.log").read_text()
for view in (text,outer):
    assert str(root) not in view and env["PROBE_SECRET"] not in view and "fake-signature" not in view
    assert "<GITHUB_WORKSPACE>" in view and "<redacted>" in view
assert msg in text and "::stop-commands::" in text
sys.stdout.buffer.write(p.stdout)
for name, path in (("native","native/check.log"),("legacy","legacy/g2-v0.5/v0.5.log"),
                   ("cost","cost/raw/check.stderr"),("public","public/primary/example/build.err")):
    hold.write_text(json.dumps({"phase":name}))
    f = obs/path
    f.parent.mkdir(exist_ok=True,parents=True)
    f.write_bytes(msg.encode())
    if name=="native":
        (f.parent/"events.jsonl").write_text(json.dumps({"stage":"check"})+"\n")
    nested(obs)
hold.write_text(json.dumps({"phase":"local-original"}))
(logs/"local-original.log").write_text("excluded")
nested(obs)
assert len(list(dest.glob("*.log")))==6 and not (dest/"local-original.log").exists()
assert all(source in f.read_text() for f in dest.glob("*.log") if f.name!="suite.log")
print("PASS: exit code, source location, nested public diagnostics, redaction and local exclusion")
