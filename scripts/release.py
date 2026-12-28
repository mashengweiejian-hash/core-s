"""Build a checked bundle from this checkout's installed executable. Never publish."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
M3 = ROOT / "scripts/v04/m3"


def run():
    if not __debug__ or os.environ.get("CARGO_NET_OFFLINE") != "true":
        raise RuntimeError("enable assertions and offline Cargo")
    work = Path(os.environ["RUNNER_TEMP"]).resolve()
    exe = work / "core-install/bin" / ("cargo-core.exe" if os.name == "nt" else "cargo-core")
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if rev != os.environ.get("GITHUB_SHA", rev):
        raise RuntimeError("checkout and request disagree")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise RuntimeError("release requires a clean checkout")

    def task(script, *args):
        subprocess.run([sys.executable, "-Bu", script, *args], cwd=ROOT, check=True)

    task(ROOT / "scripts/v04/mixed/accept.py", work / "invoice", exe)
    events = [json.loads(line) for line in (work / "invoice/records/events.jsonl").read_bytes().splitlines()]
    checks = [row for row in events if "expected" in row]
    if (len(checks) != 161 or events[-1]["case"] != "complete"
            or any(row["actual"] != row["expected"] for row in checks)):
        raise RuntimeError("incomplete invoice-import run")
    print("invoice-import verified", len(checks), flush=True)
    for version, folder, flag in (("v0.5", "invoice-v05", "--v05"), ("v0.6", "invoice-v06", "--v06"),
                                  ("v0.8", "invoice-current", "--current")):
        task(ROOT / "scripts/v04/mixed/accept.py", work / folder, exe, flag)
        events = [json.loads(line) for line in (work / folder / "records/events.jsonl").read_bytes().splitlines()]
        checks = [row for row in events if "expected" in row]
        expected = 29 if version == "v0.8" else 25
        if (len(checks) != expected or events[-1].get("rules") != version or events[-1]["case"] != "complete"
                or any(row["actual"] != row["expected"] for row in checks)):
            raise RuntimeError(f"incomplete {version} invoice-import receipt")
        print(f"invoice-import {version} check / query / impact / verify / replay passed", flush=True)
    # The pinned client's only test endpoint is a local mirror of the release asset.
    client_dir = work / "binstall"
    task(M3 / "client.py", client_dir, *sys.argv[1:])
    client = client_dir / ("cargo-binstall.exe" if os.name == "nt" else "cargo-binstall")
    task(M3 / "dist.py", work / "native-release", exe, client, rev)
    subprocess.run(["git", "diff", "--exit-code"], check=True, cwd=ROOT)


if __name__ == "__main__":
    run()
