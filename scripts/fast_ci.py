"""Plan fast jobs from the Cargo graph. Full evidence runs live only in rc.yml."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

from ci import ROOT, call

# Run independent, public comparison lanes in parallel on hosted CI.
PARALLEL = os.environ.get("GITHUB_ACTIONS") == "true"


G5 = {
    "pr": "scripts/check_pr_gate.py",
    "readonly": "scripts/check_readonly.py",
    "public97": "scripts/g5_public/check.py",
    "guard": "scripts/rc_guard/check.py",
}


def output(*cmd):
    return subprocess.check_output(cmd, cwd=ROOT, text=True)


def workspace():
    doc = json.loads(output("cargo", "metadata", "--format-version=1", "--no-deps", "--locked", "--offline"))
    return {p["name"]: p for p in doc["packages"]}


def changed():
    # Compare PR merge results to the target. A first branch push has no before SHA.
    base = os.environ.get("BASE_SHA", "")
    if base and not base.strip("0"):
        try:
            base = output("git", "merge-base", "HEAD", "origin/main").strip()
        except subprocess.CalledProcessError:
            return None
    if not re.fullmatch("[a-f0-9]{40}", base):
        return None
    try:
        return output("git", "diff", "--no-renames", "--name-only", "-z", base, "HEAD").split("\0")[:-1]
    except subprocess.CalledProcessError:
        return None  # force push with unreachable parent: all fast gates, never RC


def select(files, packages):
    touched, jobs = set(), set()
    broad = not files
    for path in files or []:
        parts = path.split("/")
        if path in ("scripts/check_library.py", "scripts/vscode/library.js"):
            jobs.add("bare")
        elif path.startswith(("docs/v0.8/capabilities.",)):
            jobs.add("contracts")
        elif path.startswith(("scripts/rc_guard/", "docs/v0.7/research/")):
            jobs.add("guard")
        elif path.startswith("scripts/g5_public/"):
            jobs.add("public97")
        elif path in ("scripts/pr_gate.py", "scripts/check_pr_gate.py", "docs/v0.7/pr-gate.yml"):
            jobs.add("pr")
        elif path in ("skills/core-rust/scripts/readonly.py", "scripts/check_readonly.py"):
            jobs.add("readonly")
        elif path == "scripts/check_m2.py":
            jobs.add("reuse")
        elif path.startswith("scripts/v05/"):
            jobs.add("public97")
        elif path.startswith(("editors/vscode/", "scripts/vscode/")):
            jobs.add("vscode")
        elif path.endswith(".md") or path.startswith("docs/"):
            continue
        elif path.startswith(("crates/core-engine/tests/fixtures/", "crates/core-engine/tests/bindings/",
                              "crates/core-engine/tests/contracts.rs")):
            jobs.update(("fmt", "contracts"))
        elif parts[0] == "crates" and len(parts) >= 3 and parts[1] in packages:
            touched.add(parts[1])
        elif path in ("scripts/ci.py", "scripts/fast_ci.py", "scripts/e2e.py") or path.startswith(".github/workflows/"):
            jobs.update(("fmt", "sdk", "rules", "contracts", "rust"))
        elif path in ("scripts/check_enqueue.py", "scripts/check_m5_diff.py"):
            jobs.add("diff")
        elif path in ("scripts/session_client.py", "scripts/check_session.py", "scripts/check_session_parity.py"):
            jobs.add("session")
        elif path == "scripts/check_lsp.py" or path.startswith("scripts/lsp_"):
            jobs.add("lsp")
        elif path.startswith(("scripts/g4/", "scripts/check_os.py")):
            jobs.add("g4os")
        elif path == "scripts/check_bare.py":
            jobs.add("bare")
        elif path == "scripts/check_rules.py":
            jobs.add("rules")
        elif path in ("scripts/check_sdk.py", "scripts/check_m5_protocol.py") or path.startswith("skills/"):
            jobs.add("sdk")
        else:
            broad = True
    if broad:
        jobs.update(("fmt", "sdk", "rules", "contracts"))
        touched.update(packages)
    if "rust" in jobs and not touched:
        touched.update(packages)
    # Include transitive callers, even for a leaf-only change to core-spec.
    while True:
        more = {name for name, p in packages.items()
                if any(d["name"] in touched for d in p["dependencies"])}
        if more <= touched:
            break
        touched.update(more)
    if touched:
        jobs.update(("fmt", "rust"))
    if "core-engine" in touched:
        jobs.add("contracts")
    if "cargo-core" in touched:
        jobs.update(("rules", "sdk"))
    if "core-contracts" in touched:
        jobs.add("sdk")
    if broad or any(path.startswith((".github/workflows/ci.yml", "crates/cargo-core/src/diff/", "scripts/check_diff.py",
                                    "skills/core-rust/scripts/agent.py")) for path in files or []):
        jobs.add("diff")
    # Check CLI coexistence and frozen evidence whenever session isolation changes.
    if any(path.startswith(("crates/cargo-core/src/serve/", "crates/cargo-core/src/native/"))
           for path in files or []):
        jobs.update(("contracts", "diff"))
    if "cargo-core" in touched or "scripts/fast_ci.py" in (files or []):
        jobs.update(("session", "lsp", "reuse"))
    if broad or any(path.startswith(("crates/cargo-core/src/serve/lsp/", "scripts/fast_ci.py",
                                     ".github/workflows/ci.yml")) for path in files or []):
        jobs.add("vscode")
    if broad or any(p in (".github/workflows/ci.yml", "scripts/fast_ci.py") for p in files or []):
        jobs.update(G5)
    if "skills/core-rust/scripts/agent.py" in (files or []):
        jobs.update(("pr", "readonly"))
    return sorted(jobs), sorted(touched)


def check_selection(packages):
    # Fail closed if the expected reverse edges or fixture-only path disappear.
    for changed_path, want, dependents in [
        ("docs/build.md", set(), set()),
        ("scripts/check_library.py", {"bare"}, set()),
        ("scripts/vscode/library.js", {"bare"}, set()),
        ("docs/v0.7/pr-gate.yml", {"pr"}, set()),
        ("scripts/check_readonly.py", {"readonly"}, set()),
        ("scripts/g5_public/cohort.py", {"public97"}, set()),
        ("docs/v0.7/research/probe.rs", {"guard"}, set()),
        ("scripts/rc_guard/control.py", {"guard"}, set()),
        ("editors/vscode/client.js", {"vscode"}, set()),
        ("scripts/vscode/driver.js", {"vscode"}, set()),
        ("scripts/check_lsp.py", {"lsp"}, set()),
        ("scripts/check_m2.py", {"reuse"}, set()),
        ("scripts/check_session.py", {"session"}, set()),
        ("scripts/check_session_parity.py", {"session"}, set()),
        ("scripts/session_client.py", {"session"}, set()),
        ("crates/cargo-core/src/serve/mod.rs", {"fmt", "rules", "rust", "sdk", "session", "lsp", "reuse", "contracts", "diff"},
         {"cargo-core"}),
        ("docs/v0.8/capabilities.json", {"contracts"}, set()),
        ("scripts/v05/pkg-config.patch", {"public97"}, set()),
        ("crates/core-engine/tests/fixtures/panic/dead/input.rs", {"fmt", "contracts"}, set()),
        ("crates/core-engine/src/rules.rs", {"fmt", "rust", "contracts", "rules", "sdk", "session", "lsp", "reuse"},
         {"core-engine", "cargo-core"}),
        ("crates/core-spec/src/lib.rs", {"fmt", "rust", "contracts", "rules", "sdk", "session", "lsp", "reuse"}, set(packages)),
        ("scripts/check_rules.py", {"rules"}, set()),
        ("scripts/check_enqueue.py", {"diff"}, set()),
        ("scripts/check_m5_diff.py", {"diff"}, set()),
        ("scripts/check_m5_protocol.py", {"sdk"}, set()),
    ]:
        jobs, selected = select([changed_path], packages)
        if set(jobs) != want or set(selected) != dependents:
            raise ValueError(f"incorrect plan for {changed_path}: {jobs}, {selected}")


def plan():
    files, packages = changed(), workspace()
    check_selection(packages)
    jobs, selected = select(files, packages)
    if PARALLEL and (os.environ.get("GITHUB_REF") in ("refs/heads/dev/v1.0-m3", "refs/heads/dev/v1.0-m4") or "scripts/check_semantics.py" in (files or [])):
        jobs = sorted(set(jobs) | {"rules", "bare", "public97", "sdk", "diff", "lsp", "pr", "readonly", "reuse", "vscode", "guard"})
    if PARALLEL and ("rules" in jobs or any(
            p.startswith(("scripts/g2/", "scripts/check_layout.py", "scripts/check_guards.py",
                          "scripts/g4/", "scripts/check_os.py", "scripts/event_board/", "examples/event-board/", "docs/v0.8/", "editors/vscode/",
                          "scripts/vscode/", "skills/core-rust/scripts/os_readonly.py")) for p in files or [])):
        # Keep target denominators and work directories independent. An engine
        # change must also exercise the full workspace and both frozen matrices.
        selected = sorted(packages)
        jobs = sorted(set(jobs) | {"fmt", "rust", "contracts", "rules", "session",
                                   "g2host", "g2arm", "g2x86", "g3host", "g3arm", "g3x86", "g4os", "g4v10"})
        jobs.insert(0, jobs.pop(jobs.index("g4os")))
    if PARALLEL and "rules" in jobs:
        jobs[:0] = ["g3migration", "g2v10arm", "g2v10soft", "g2v10x86"]
    if PARALLEL and "rules" in jobs and "bare" not in jobs:
        jobs.append("bare")
    if PARALLEL and "session" in jobs:
        jobs.append("parity")
    if PARALLEL and "diff" in jobs:
        jobs.append("m5diff")
    if PARALLEL:
        # Give the two-package cohort, long Windows checks and workspace tests
        # the earliest available runners. Preserve every selected job.
        early = ("g4v10", "public97", "g4os", "diff", "m5diff", "rust", "g3migration")
        jobs.sort(key=lambda job: early.index(job) if job in early else len(early))
    # The plan job doubles as the documentation gate. Do not feed PR paths to a shell.
    for rel in (files if files is not None else output("git", "ls-files", "*.md").splitlines()):
        path = ROOT / rel
        if not rel.endswith(".md") or not path.is_file():
            continue
        data = path.read_text(encoding="utf-8")
        if len(re.findall(r"^\s*```", data, re.M)) % 2:
            raise ValueError(f"unclosed fence in {rel}")
        for href in re.findall(r"\]\(([^()\s]+)\)", data):
            dest = href.split("#", 1)[0]
            if not dest or ":" in dest:
                continue
            target = (path.parent / unquote(dest)).resolve()
            if not target.is_relative_to(ROOT) or not target.exists():
                raise ValueError(f"missing local link in {rel}: {dest}")
    include = [{"task": x, "os": os_name} for x in jobs
               for os_name in (["ubuntu-latest"] if x == "fmt" else ["ubuntu-latest", "windows-latest"])]
    result = {"matrix": {"include": include}, "packages": selected, "run": bool(include)}
    print(json.dumps(result, indent=2))
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            for key, val in result.items():
                print(f"{key}={json.dumps(val)}", file=out)


def matrix():
    # The OS gate owns the two independent renders of the published 80 rows.
    call("cargo", "test", "--locked", "-p", "core-engine", "--test", "contracts")


def rust():
    packages = workspace()
    names = json.loads(os.environ.get("PACKAGES", "[]")) or sorted(packages)
    flags = [arg for p in names for arg in ("-p", p)]
    call("cargo", "clippy", "--locked", *flags, "--all-targets", "--", "-D", "warnings")
    for name in names:
        # The matrix lane owns contracts. Discover other integration tests from Cargo.
        args = []
        if name == "core-engine":
            args.append("--lib")
            for target in packages[name]["targets"]:
                if "test" in target["kind"] and target["name"] != "contracts":
                    args.extend(("--test", target["name"]))
        call("cargo", "test", "--locked", "-p", name, *args)
        if name == "core-engine":
            call("cargo", "test", "--locked", "-p", name, "--doc")


def run(task):
    if task == "plan":
        subprocess.run([sys.executable, "-B", "scripts/check_contracts.py", "--quiet"], cwd=ROOT, check=True)
        return plan()
    if task == "fmt":
        return call("cargo", "fmt", "--all", "--check")
    if task.startswith("g2v10") or task in ("g3migration", "bare", "g2host", "g2arm", "g2x86", "g2all", "g3host", "g3arm", "g3x86", "g3all", "g4os", "g4v10"):
        if PARALLEL:
            if (os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
                    or os.environ.get("RUNNER_OS") not in ("Linux", "Windows")):
                raise RuntimeError("bare targets require an isolated hosted runner")
            if task not in ("g2host", "g3host"):
                targets = ["aarch64-unknown-none", "x86_64-unknown-none"]
                if task in ("bare", "g3migration", "g4v10") or task.startswith("g2v10"):
                    targets.append("aarch64-unknown-none-softfloat")
                call("rustup", "target", "add", *targets)
            call("cargo", "fetch", "--locked")
            call("cargo", "fetch", "--locked", "--manifest-path", "examples/starter/Cargo.toml")
        os.environ["CARGO_NET_OFFLINE"] = "true"
        call("cargo", "build", "--frozen", "-p", "cargo-core", "--config", "profile.dev.package.sha2.opt-level=3")
        target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
        os.environ["PATH"] = str(target / "debug") + os.pathsep + os.environ["PATH"]
        if task == "g4v10":
            call(sys.executable, "-B", "scripts/vscode/package.py", "--out", target / task)
            return call(sys.executable, "-Bu", "scripts/event_board/check.py", target / task)
        if task == "g4os":
            call(sys.executable, "-B", "scripts/vscode/package.py", "--out", target / "g4os")
            return call(sys.executable, "-Bu", "scripts/check_os.py", target / "g4os")
        if task == "g3migration":
            from m2_measure import preflight, fixture, RULE
            assert RULE == "v0.8"
            pins = preflight()
            for name, case in pins["cases"].items():
                fixture(name, case)
            print("G3-RECORD", json.dumps(dict(case="cost_inputs", rules=RULE, arms=2,
                                               fixtures=sorted(pins["cases"]), timed_pairs=0)), flush=True)
            return call(sys.executable, "-Bu", "scripts/check_migration.py")
        if task.startswith("g3"):
            return call(sys.executable, "-Bu", "scripts/check_guards.py", task[2:])
        if task.startswith("g2v10"):
            return call(sys.executable, "-Bu", "scripts/check_semantics.py", task[5:], "--published")
        if task.startswith("g2"):
            return call(sys.executable, "-Bu", "scripts/check_layout.py", task[2:])
        call(sys.executable, "-Bu", "scripts/check_bare.py")
        return call(sys.executable, "-Bu", "scripts/check_library.py")
    if task in G5:
        receipts = ROOT / "target/g5"
        receipts.mkdir(parents=True, exist_ok=True)
        os.environ["CORE_G5_OUT"] = str(receipts)
        if task == "guard":
            return call(sys.executable, "-Bu", G5[task])
    if os.environ.get("GITHUB_ACTIONS") == "true":
        call("cargo", "fetch", "--locked")
        if task in G5 or task in ("sdk", "rules", "diff", "session", "lsp", "reuse", "parity", "m5diff", "vscode"):
            call("cargo", "fetch", "--locked", cwd=ROOT / "examples/starter")
    os.environ["CARGO_NET_OFFLINE"] = "true"
    if task == "contracts":
        return matrix()
    if task == "rust":
        if set(json.loads(os.environ.get("PACKAGES", "[]"))) == set(workspace()):
            call("cargo", "clippy", "--workspace", "--all-targets", "--frozen", "--", "-D", "warnings")
            return call("cargo", "test", "--workspace", "--frozen", "--no-fail-fast")
        return rust()
    if task not in G5 and task not in ("sdk", "rules", "diff", "session", "lsp", "reuse", "parity", "m5diff", "vscode"):
        raise ValueError(task)
    call("cargo", "build", "--locked", "-p", "cargo-core")
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
    os.environ["PATH"] = str(target / "debug") + os.pathsep + os.environ["PATH"]
    if task in G5:
        return call(sys.executable, "-Bu", G5[task])
    if task == "vscode":
        call("rustc", "-vV")
        call("cargo", "-V")
        for name in ("client", "extension"):
            call("node", "--check", "editors/vscode/" + name + ".js")
        call("node", "--check", "scripts/vscode/driver.js")
        call(sys.executable, "-B", "scripts/vscode/package.py", "--out", target / "g4")
        return call(sys.executable, "-Bu", "scripts/vscode/editor.py", "--bundle", target / "g4")
    if task == "lsp":
        return call(sys.executable, "-Bu", "scripts/check_lsp.py", "--debug")
    if task == "reuse":
        return call(sys.executable, "-Bu", "scripts/check_m2.py", "--debug")
    if task == "m5diff":
        return call(sys.executable, "-Bu", "scripts/check_m5_diff.py")
    if task == "parity":
        from m2_ci import official
        os.environ["CORE_SESSION_RELEASE"] = str(official())
        return call(sys.executable, "-Bu", "scripts/check_session_parity.py")
    if task == "session":
        call(sys.executable, "-Bu", "scripts/check_session.py", "--debug")
        if PARALLEL:  # In its own parallel lane with the verified release binary.
            return
        return call(sys.executable, "-Bu", "scripts/check_session_parity.py")
    call(sys.executable, "-Bu", f"scripts/check_{task}.py")
    if task == "diff":
        call(sys.executable, "-Bu", "scripts/check_enqueue.py")
        if not PARALLEL:
            call(sys.executable, "-Bu", "scripts/check_m5_diff.py", "--demo")
    if task == "sdk":
        call(sys.executable, "-Bu", "scripts/check_m5_protocol.py")


if __name__ == "__main__":
    run(sys.argv[1])
