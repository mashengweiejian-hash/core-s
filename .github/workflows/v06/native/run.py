"""One-shot host-native checks. Outputs are evidence only, never release assets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import traceback


COMMIT = "5c0f7dd878d71196e7fb3553307ce77418f2a650"
JUDGE = "95da66d190ceff19b4d81a43076e5b021f0a027a"
PHASES = ("gates", "protocol", "prior", "previous", "demos", "package", "install")
PROGRAM = "cargo-core.exe" if os.name == "nt" else "cargo-core"
PROBE = Path(__file__).resolve(strict=True).with_name("probe.py")
PY = [sys.executable, "-Bu"]
M3 = Path("scripts/v04/m3")


def need(test, detail):
    if not test:
        raise RuntimeError(detail)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def text(*argv):
    return sp.check_output(argv, text=True, timeout=30).strip()


class Check:
    def __init__(self, args, output):
        self.out = output
        self.exe = args.binary.resolve(strict=True)
        self.binary = sha(self.exe)
        self.phases = PHASES if args.phase == "all" else [args.phase]
        self.facts = {}
        self.env = dict(os.environ, CARGO_NET_OFFLINE="true", CARGO_TERM_COLOR="never",
                        PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                        PATH=str(self.exe.parent) + os.pathsep + os.environ["PATH"])
        self.env.pop("CARGO_TARGET_DIR", None)
        need(__debug__ and not self.env.get("PYTHONOPTIMIZE"), "assertions required")
        need(self.exe.name == PROGRAM and self.exe.samefile(
            shutil.which("cargo-core", path=self.env["PATH"])), "locked executable resolution")
        need(Path(self.env["CARGO_HOME"]).is_dir(), "isolated offline crate cache required")
        if sys.platform == "darwin":
            tmp = Path(self.env["TMPDIR"])
            need(tmp == tmp.resolve(strict=True) == Path(self.env["RUNNER_TEMP"])
                 and Path(tempfile.gettempdir()).resolve() == tmp, "physical scratch directory")
        if os.name == "nt":
            need(shutil.which("dumpbin.exe") and self.env.get("LIB"), "MSVC environment required")

    def guard(self):
        if self.env.get("RC_STOP_FILE"):
            need(not Path(self.env["RC_STOP_FILE"]).exists(), "joint stop requested")
        need(sha(self.exe) == self.binary, "locked executable changed")

    def audit(self):
        self.guard()
        need(text("git", "rev-parse", "HEAD") == COMMIT, "wrong candidate")
        need(not text("git", "--no-optional-locks", "status", "--porcelain"), "checkout changed")

    def step(self, label, *argv, client=None):
        self.guard()
        env = self.env.copy()
        if client:
            need(sha(client) == self.binary, "installed program changed")
            env["PATH"] = str(client.parent) + os.pathsep + env["PATH"]
            need(client.samefile(shutil.which("cargo-core", path=env["PATH"])), "installed resolution")
        print("BEGIN native", label, flush=True)
        started = time.time()
        begin = time.monotonic()
        log = self.out / (label + ".log")
        with log.open("xb") as fd:
            result = sp.run(argv, stdout=fd, stderr=sp.STDOUT, env=env)
        event = dict(stage=label, start=started, seconds=round(time.monotonic() - begin, 3),
                     exit=result.returncode, binary=sha(self.exe), log_sha256=sha(log), commit=COMMIT)
        with (self.out / "events.jsonl").open("ab") as fd:
            fd.write(encode(event))
        print("END native", label, event["exit"], event["seconds"], flush=True)
        need(result.returncode == 0, f"failed {label}, exit {result.returncode}")
        self.guard()
        if client:
            need(sha(client) == self.binary, "installed CLI modified")
        return log

    def control(self, label, op, *args, installed=None):
        return self.step(label, *PY, PROBE, op, installed or self.exe, *args, client=installed)

    def capture(self, path, dest):
        target = self.out / dest
        with target.open("xb") as fd:
            fd.write(path.read_bytes())
        return target

    def record_lab(self, task, name, directory, last):
        events = directory / "records/events.jsonl"
        try:
            task()
        finally:
            if events.exists():
                self.capture(events, name + ".jsonl")
        data = rows(self.out / (name + ".jsonl"))
        need(data[0]["case"] == "registered" and data[0]["cli"] == self.binary
             and data[-1]["case"] == last, "incomplete lab " + name)
        if "cli" in data[-1] or "binary" in data[-1]:
            need(data[-1].get("cli", data[-1].get("binary")) == self.binary, "lab executable")
        return data

    def gates(self, work):
        for test in ("sdk", "native"):
            self.step(test, *PY, f"scripts/check_{test}.py")
        self.control("onboard", "onboard")
        for v in ("v0.5", "v0.6"):
            self.control("timing-" + v, "timing", v)
        log = self.step("starter", *PY, "scripts/v05/public.py", "--compare-v05", "--only",
                        "controls", "--cli", self.exe)
        controls, = [json.loads(line) for line in log.read_bytes().splitlines() if line.startswith(b"{")]
        need(len(controls) == 8 and all("v0.5" in r for r in controls.values()), "starter controls")
        self.facts["starter_controls"] = len(controls)
        self.step("diff", *PY, "scripts/check_diff.py")
        self.control("historical-diff", "history")

    def protocol(self, work):
        tests = {"receipt_binding": "complete", "replay_receipt": "replay-receipt-complete",
                 "broker": "broker-complete", "views": "strict-soft"}
        facts = {}
        for name, last in tests.items():
            directory = work / name
            extra = ["soft"] if name == "views" else []
            events = self.record_lab(
                lambda: self.step(name, *PY, M3 / (name + ".py"), directory, self.exe, *extra),
                name, directory, last)
            facts[name] = len(events)
            if name == "receipt_binding":
                need(events[-1]["total"] == 365 == sum(r["case"] == "binding" for r in events),
                     "receipt binding coverage")
            if name == "replay_receipt":
                need(sum(r["case"] == "receipt" for r in events) == 42
                     and sum(r["case"] == "live" for r in events) == 4
                     and sum(r["case"] == "sources" for r in events) == 2, "replay receipt coverage")
        self.facts["protocol_events"] = facts

    def prior(self, work):
        self.step("reference-style", "rustfmt", "--edition", "2021", "--check",
                  "scripts/m2b/top_up.rs", "scripts/m2c/separator.rs", "scripts/m2c/net.rs",
                  "scripts/m3/observe.rs")
        for test in ("m2a", "m2b", "top_up", "m2c", "slices", "m3"):
            self.step(test, *PY, f"scripts/check_{test}.py")

    def previous(self, work):
        need(text("git", "rev-parse", JUDGE + "^{commit}") == JUDGE, "public trial source")
        for v in ("v0.3", "v0.4"):
            directory = work / v
            try:
                self.step("public-" + v, *PY, "scripts/v04/public.py", directory, self.exe, v)
            finally:
                refs = list(directory.rglob("decisions.jsonl"))
                if len(refs) == 1:
                    self.capture(refs[0], v + ".jsonl")
            data = rows(self.out / (v + ".jsonl"))
            need(len(data) == 102 and all(r["passed"] for r in data), "public trial " + v)
            self.facts["public_" + v] = len(data)

    def demos(self, work):
        for v, count in (("v0.4", 161), ("v0.5", 25), ("v0.6", 25)):
            name = "invoice-" + v
            directory = work / ("i" + v[-1])

            def task():
                if v == "v0.6":
                    self.control(name, "invoice", directory)
                else:
                    self.step(name, *PY, "scripts/v04/mixed/accept.py", directory, self.exe,
                              *(["--current"] if v == "v0.5" else []))

            data = self.record_lab(task, name, directory, "complete")
            checks = [r for r in data if "expected" in r]
            need(len(checks) == count and all(r["actual"] == r["expected"] for r in checks)
                 and any(r["case"] == "l2" and r["attempts"] == 411 for r in data)
                 and data[-1]["cli"] == self.binary and data[-1].get("rules", "v0.4") == v,
                 "incomplete invoice " + v)
            self.facts[name] = len(checks)
        demo_log = self.step("demos", *PY, "scripts/ci.py", "demos").read_bytes()
        for name in ("starter", "credit", "file-link", "queue-demo"):
            for version in ("default", "v0.2", "v0.3", "v0.4"):
                need(f"{version} {name} replay BOUNDED_PASS".encode() in demo_log, "missing legacy demo")
            self.control("v0.6-" + name, "demo", name)
        self.facts["workspaces"] = ["starter", "credit", "file-link", "queue-demo", "invoice-import"]

    def package(self, work):
        log = self.control("packages", "packages").read_bytes().decode("utf-8", errors="replace")
        entries = re.findall(r"(?m)^([\w-]+)-0\.5\.0\.crate ([a-f0-9]{64})\r?$", log)
        need([k for k, _ in entries] == ["core-spec", "core-contracts", "core-engine",
                                          "core-verify", "cargo-core"], "archive coverage")
        for rule in ("", "v0.6 "):
            for cmd, status in (("check", "PASS"), ("verify", "BOUNDED_PASS")):
                need(f"version-only consumer {rule}{cmd} {status}" in log, "consumer coverage")
        self.facts["archives"] = dict(entries)

    def install(self, work):
        local = [self.env["LOCAL_CLIENT"]] if "LOCAL_CLIENT" in self.env else []
        need(sys.platform != "darwin" or local, "local pinned Mac client required")
        self.step("client", *PY, M3 / "client.py", work / "client", *local)
        client = work / "client" / ("cargo-binstall.exe" if os.name == "nt" else "cargo-binstall")
        dist = work / "dist"
        self.step("install", *PY, M3 / "dist.py", dist, self.exe, client, COMMIT)
        receipt = json.loads(self.capture(dist / "receipt.json", "install.json").read_bytes())
        pin = self.capture(dist / "bundle/SHA256SUMS", "bundle.sha256")
        build = receipt["build"]
        need(build["binary"] == self.binary and build["version"] == build["sdk"] == "0.5.0"
             and build["revision"] == COMMIT and build["lock"] == sha(Path("Cargo.lock"))
             and receipt["client"] == "1.30.0" and receipt["pin"] == sha(pin)
             and receipt["compiler_installs"] == receipt["global_config_writes"] == 0, "native receipt")
        for mode in ("ordinary", "binstall"):
            self.control("v0.6-" + mode, "demo", "starter", installed=dist / mode / PROGRAM)
        self.step("rollback", *PY, M3 / "negative.py", dist)
        result = json.loads(self.capture(dist / "negative.json", "negative.json").read_bytes())
        need(result["rejected"] == 28 and result["locked"] == (os.name == "nt")
             and all(result[k] for k in ("ordinary", "upgrade", "rollback", "spaces", "unicode",
                                         "foreign", "uninstalled")), "installer negatives")
        self.facts["native_bundle_pin"] = receipt["pin"]

    def run(self):
        self.audit()
        version = text(self.exe, "--version")
        need(version == "cargo-core 0.5.0 (rules v0.5 default, v0.1, v0.2, v0.3, v0.4 and v0.6 opt-in)",
             "CLI version or defaults")
        about = dict(commit=COMMIT, binary=self.binary, version=version, phases=self.phases)
        (self.out / "start.json").write_bytes(encode(about))
        for phase in self.phases:
            if sys.platform == "darwin" and "RC_STOP_FILE" in self.env and phase in ("protocol", "demos", "package", "install"):
                sys.path.insert(0, str(Path(self.env["E"])/"tools"))
                import local
                local.quiet(phase, self.guard)
            self.audit()
            with tempfile.TemporaryDirectory(prefix="n-") as tmp:
                getattr(self, phase)(Path(tmp).resolve(strict=True))
            self.audit()
        (self.out / "complete.json").write_bytes(encode(dict(about, **self.facts)))
        print("PASS native", *self.phases, flush=True)


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--root", required=True, type=Path)
    args.add_argument("--binary", required=True, type=Path)
    args.add_argument("--out", required=True, type=Path)
    args.add_argument("--phase", choices=("all", *PHASES), default="all")
    opt = args.parse_args()
    output = opt.out.resolve()
    opt.binary = opt.binary.resolve(strict=True)
    os.chdir(opt.root.resolve(strict=True))
    need(not output.is_relative_to(Path.cwd().resolve()), "use an external output directory")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        Check(opt, output).run()
    except BaseException:
        (output / "failure.txt").write_text(traceback.format_exc(), encoding="utf-8")
        print("HOLD native", flush=True)
        raise


if __name__ == "__main__":
    main()
