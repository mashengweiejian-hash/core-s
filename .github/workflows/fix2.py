"""Isolated public easings observer check. No release or historical suites."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path.cwd() / "docs/v0.6"))
import baseline as m0
from v05 import public as pkg

NAME = "easings-0.1.0"
WIN = sys.platform == "win32"
OUT = Path(sys.argv[1]).resolve()
CLI = Path(sys.argv[2]).resolve(strict=True)
CAT = json.loads((m0.HERE / "pilots.json").read_bytes())
META = CAT["projects"][NAME]


def archives():
    if len(sys.argv) == 4:
        return Path(sys.argv[3]).resolve(strict=True)
    folder = OUT.parent / "archives"
    folder.mkdir()
    pins = {n: v["archive"] for n, v in CAT["projects"].items()}
    pins[pkg.ARCHIVE] = pkg.SHA
    for name, digest in pins.items():
        path = folder / (name + ".crate")
        crate = name.rsplit("-", 1)[0]
        subprocess.run(["curl.exe" if WIN else "curl", "--fail", "--location", "--silent",
                        "--show-error", "--proto", "=https", "--retry", "3", "--max-time", "60",
                        "--output", path, f"https://static.crates.io/crates/{crate}/{path.name}"],
                       check=True)
        m0.require(m0.sha(path) == digest, "archive mismatch")
    return folder


def observe(base, archive):
    env = m0.prepare(base, CLI)
    logs = base / "logs"
    target = Path(env["CARGO_TARGET_DIR"]) / "debug"

    def clean(text):
        return text.replace(str(base), "<TEMP>").replace(base.as_posix(), "<TEMP>")

    try:
        app, _, tests, _ = m0.project(base, env, logs, archive, NAME, META, CAT["policy"])
        m0.require(tests["separate_finiteness"] == 66, "probe count")
        result = dict(platform=sys.platform, counts=tests, archive=m0.sha(archive),
                      observer=m0.sha(target / "observe.rs"))
        for tool in ("rustc", "cargo"):
            result[tool] = subprocess.check_output([tool, "-V"], text=True).strip()
        for kind in ("native", "marked"):
            messages = (logs / (kind + "-build.out")).read_bytes()
            artifacts = {}
            for line in messages.splitlines():
                record = json.loads(line)
                if record["reason"] != "compiler-artifact":
                    continue
                paths = [Path(f).relative_to(base).as_posix() for f in record["filenames"]]
                artifacts.setdefault(record["target"]["name"], []).extend(paths)
            codes = {step: int((logs / f"{kind}-{step}.rc").read_text())
                     for step in ("build", "test", "observer-build", "observer")}
            result[kind] = dict(artifacts=artifacts, codes=codes,
                                links=[clean(v) for v in m0.observer_links(messages)])
            print(kind, json.dumps(result[kind], sort_keys=True), flush=True)

        # Hold the source, top-level rlib, compiler and working directory fixed.
        # Only change the search path for the transitive proc macro.
        files = result["marked"]["artifacts"]["core_contracts"]
        suffix = {"win32": ".dll", "darwin": ".dylib", "linux": ".so"}[sys.platform]
        macro, = [base / f for f in files if f.endswith(suffix)]
        m0.require(macro.is_file(), "missing proc macro")
        binary = target / ("control.exe" if WIN else "control")
        def control(directory, label):
            cmd = ["rustc", "--edition=2021", target / "observe.rs", "-L", f"dependency={directory}",
                   "--extern", f"easings={target / 'libeasings.rlib'}", "-o", binary]
            proc = subprocess.run(cmd, cwd=app, env=env, capture_output=True, timeout=180)
            error = clean(proc.stderr.decode(errors="replace"))
            print(label, clean(str(directory)), proc.returncode, error, flush=True)
            result[label] = dict(directory=clean(str(directory)), rc=proc.returncode, stderr=error)
            if proc.returncode:
                m0.require(label == "legacy" and "E0463" in error and "core_contracts" in error,
                           "unexpected compiler error")
            else:
                subprocess.run([binary], cwd=app, env=env, check=True, timeout=180)

        control(target / "deps", "legacy")
        if macro.parent != target / "deps":
            control(macro.parent, "macro_only")
        m0.dump(OUT / "easings.json", result)
    finally:
        for rc in logs.glob("*.rc"):
            if rc.read_text() != "0":
                print(rc.name, clean(rc.with_suffix(".err").read_text(errors="replace")))


OUT.mkdir(parents=True)
inputs = archives()
with tempfile.TemporaryDirectory(prefix="fix2 observer ") as tmp:
    observe(Path(tmp).resolve(), inputs / (NAME + ".crate"))
