"""The probe and the fix use identical versions, workspaces and frozen arguments."""
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

from diagnostics import execute, publish, public

public()
out = Path(os.environ["GITHUB_WORKSPACE"])/"diagnostics"
out.mkdir()
target = {"linux": "x86_64-unknown-linux-gnu", "win32": "x86_64-pc-windows-msvc"}[sys.platform]
record = dict(commit=os.environ["PRODUCT"], target=target, steps={})


def run(label, *args):
    code = execute(label, args)
    record["steps"][label] = code
    if code:
        raise SystemExit(code)


try:
    run("toolchain", "rustup", "toolchain", "install", "1.101.0", "--profile", "minimal",
        "--component", "clippy", "--component", "rustfmt")
    for key, cmd in {"rustc":["rustc","-vV"], "clippy":["cargo","clippy","--version"],
                     "cargo":["cargo","-V"]}.items():
        record[key] = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT).strip()
        print(record[key], flush=True)
    assert record["rustc"].startswith("rustc 1.101.0 ") and "host: "+target in record["rustc"].splitlines()
    assert record["clippy"].startswith("clippy 0.1.101 ")
    os.environ["CARGO_HOME"] = str(Path(os.environ["RUNNER_TEMP"])/"core-cargo")
    assert not Path(os.environ["CARGO_HOME"]).exists()
    assert not Path("target").exists()
    for name in ["workspace","starter","credit","file-link","queue-demo","invoice-import"]:
        manifest = Path("Cargo.toml") if name=="workspace" else Path("examples")/name/"Cargo.toml"
        run("fetch-"+name,"cargo","fetch","--locked","--manifest-path",str(manifest))
    os.environ["CARGO_NET_OFFLINE"] = "true"
    run("clippy","cargo","clippy","--workspace","--all-targets","--frozen","--","-D","warnings")
except Exception as error:
    publish("driver", (getattr(error, "stdout", None) or b"")+traceback.format_exc().encode())
    sys.exit(1)
finally:
    with (out/"receipt.json").open("x",encoding="utf-8") as f:
        json.dump(record,f,sort_keys=True,indent=2)
