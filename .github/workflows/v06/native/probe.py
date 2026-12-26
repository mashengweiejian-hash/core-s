"""One isolated process per native control, invoked by run.py in the frozen checkout."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile


ROOT = Path.cwd().resolve(strict=True)
sys.path.insert(0, str(ROOT / "scripts"))
from e2e import Trial, require


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def timing(work, exe, version):
    t = Trial(work, "starter", version)
    cmd = [exe, "verify", t.symbol, "--rules", version, "--seed", "7", "--json"]
    wires = []
    for flag in ("0", "1"):
        p = sp.run(cmd, cwd=t.work, env=dict(t.env, CORE_VERIFY_TIMING=flag),
                   capture_output=True, check=True, timeout=300)
        j = json.loads(p.stdout)
        require(j["status"] == "BOUNDED_PASS" and j["l2"]["attempts"] == 340, "timing verdict")
        rows = re.findall(
            rb"core-verify spawn_us=\d+ handshake_us=\d+ responses=\d+ response_us=\d+ "
            rb"max_response_us=\d+ shutdown_us=\d+ failed=None timeout=false total_budget=false",
            p.stderr)
        require(len(rows) == int(flag), "timing stream")
        wires.append(p.stdout)
        print("timing", version, flag, len(rows), hashlib.sha256(p.stdout).hexdigest())
        for row in rows:
            print(row.decode("ascii"))
    require(wires[0] == wires[1], "timing changed verification receipt")


def onboard(work, exe):
    for name in ("core-spec", "core-contracts"):
        shutil.copytree(ROOT / "crates" / name, work / name, ignore=shutil.ignore_patterns("target"))
    app = work / "app"
    (app / "src").mkdir(parents=True)
    manifest = app / "Cargo.toml"
    manifest.write_bytes(b"[package]\nname='sample'\nedition='2021'\nversion='1.0.0'\n"
                         b"[dependencies]\n# preserve this")
    (app / "src/lib.rs").write_bytes(b"pub fn inspect(n:u32)->u32 {n}\n")

    def files():
        return {p.relative_to(app).as_posix(): (sha(p) if p.is_file() else "-", p.stat().st_mtime_ns)
                for p in [app, *app.rglob("*")]}

    def ask(command, *more):
        data = sp.check_output([exe, command, "--rules", "v0.5", "--json",
                                "--sdk", work / "core-contracts", *more], cwd=app, timeout=30)
        j = json.loads(data)
        require(j["schema"] == "core.agent.v3" and j["exit_code"] == 0
                and not j["executed"] and j["certified"] == 0, command)
        print(command, j["status"], hashlib.sha256(data).hexdigest())
        return j

    initial = files()
    require(ask("doctor")["status"] == "INSPECTED" and files() == initial, "doctor wrote files")
    plan = ask("init")
    require(plan["status"] == "PREVIEW" and files() == initial, "preview wrote files")
    before = manifest.read_bytes()
    require(ask("init", "--apply", "--expect", plan["plan_sha256"])["status"] == "APPLIED", "apply")
    require(manifest.read_bytes() == before + plan["patch"].encode()
            and files()["src/lib.rs"] == initial["src/lib.rs"], "manifest addition")
    after = files()
    require(ask("init", "--apply")["status"] == "UNCHANGED" and files() == after, "idempotence")


def history(work, exe):
    from v04.mixed.lab import Lab
    lab = Lab(work / "history", exe)
    start = "867d4cb140593c4f7122aabd991883feb4cae2ae"
    end = "b6955e5ec9ca940d7c6657ba9a2db6cfcfaee6e7"
    body = sp.check_output([exe, "diff", "--base", start, "--head", end, "--rules", "v0.5",
                            "--json", "--manifest-path", "examples/starter/Cargo.toml"],
                           env=lab.env, timeout=120)
    j = json.loads(body)
    require(j["base"]["commit"] == start and j["head"]["commit"] == end
            and j["exit_code"] == 0 and j["graph_complete"] and not j["incomplete"]
            and not j["includes_uncommitted"], "tag-to-tag starter diff")
    row, = j["records"]
    require(row["match"] == "stable_id" and not row["regressions"], "stable identity")
    for side in ("before", "after"):
        require(row[side]["entry"] == "use_units" and row[side]["evidence"] == "verified"
                and row[side]["behavior"]["executed"] is False, side)
    print(start, end, "starter stable_id verified retained", hashlib.sha256(body).hexdigest())


def demo(work, exe, name):
    # e2e.py's command-line parser stops at v0.5. Its actual Trial accepts a rule.
    trial = Trial(work, name, "v0.6")
    require(exe.samefile(shutil.which("cargo-core", path=trial.env["PATH"])), "demo CLI resolution")
    trial.exercise()


def invoice(work, exe, records):
    # Bind both the approval digest and every command, exactly as the frozen
    # --current entry point does for v0.5. The historical mutation suite stays v0.4.
    sys.path.insert(0, str(ROOT / "scripts/v04/mixed"))
    import accept
    require(accept.FLAGS == ["--rules", "v0.4", "--schema", "core.agent.v3"], "invoice flags")
    accept.FLAGS[1] = "v0.6"
    lab = accept.Lab(Path(records), exe)
    accept.main_flow(lab)
    lab.record("complete", cli=sha(exe), rules=accept.FLAGS[1])


def packages(work, exe):
    from package_check import check

    # The frozen gate rebuilds cargo-core from its unpacked crate, then runs
    # the consumer offline, with no checkout path dependency, under the default.
    check(work)
    app = work / "consumer"
    installed = work / "install/bin" / exe.name
    env = dict(os.environ, CARGO_HOME=str(work / "cargo"), CARGO_NET_OFFLINE="true",
               CARGO_TARGET_DIR=str(work / "consumer-target"),
               PATH=str(installed.parent) + os.pathsep + os.environ["PATH"])
    require(installed.samefile(shutil.which("cargo-core", path=env["PATH"])), "consumer CLI")
    print("version-only CLI from package", sha(installed))
    for args, status in ((["check"], "PASS"), (["verify", "meter::spend", "--seed", "7"], "BOUNDED_PASS")):
        data = sp.check_output(["cargo", "core", *args, "--rules", "v0.6", "--json"],
                               cwd=app, env=env, timeout=300)
        j = json.loads(data)
        require(j["status"] == status and j["rules"] == "v0.6", "v0.6 version-only consumer")
        if args[0] == "verify":
            require(j["l2"]["attempts"] == 340, "consumer domain")
        print("version-only consumer v0.6", args[0], status, hashlib.sha256(data).hexdigest())


def main():
    name, cli, *args = sys.argv[1:]
    exe = Path(cli).resolve(strict=True)
    require(__debug__ and exe.samefile(shutil.which("cargo-core")), "probe environment")
    probes = dict(timing=timing, onboard=onboard, history=history, demo=demo,
                  invoice=invoice, packages=packages)
    with tempfile.TemporaryDirectory(prefix="n-") as tmp:
        probes[name](Path(tmp).resolve(strict=True), exe, *args)


if __name__ == "__main__":
    main()
