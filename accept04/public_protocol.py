"""Unscored source preflight on the existing M3 starter control.

No holdout material. A malformed observation may be rejected at any layer.
A known mutation on Err must never be reported as satisfying unchanged(meter).
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

PRODUCT = "722a79fca8297f53a12974662465031fa22b373e"
TREE = "d66d8e86969502bbaef8ba393598b735464095d2"
BASE = "867d4cb140593c4f7122aabd991883feb4cae2ae"
SUBJECT = "meter::spend"
RULE = "on_err:unchanged:meter"
FLAGS = ["--rules", "v0.4", "--schema", "core.agent.v3", "--json"]
ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "scripts/v04/m3"))
from pairs import Lab, prepare
ENV = None
OUT = Path(os.environ["RUNNER_TEMP"]) / "public-audit"
CLI = Path(shutil.which("cargo-core")).resolve()
TEMPLATE = '''#[path = "runtime/adapter.rs"]
mod adapter;
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};

fn main() {
    adapter::drive(
        &[(SPEND.1, &[&[0, 1, 2, 4]])],
        &[],
        || Meter { remaining: 3 },
        |s| vec![("meter", s.remaining.to_string()), ("cap", "3".into())],
        |m, _, a| ((SPEND.2)(m, a[0] as u8).err().unwrap_or(0).into(), vec![]),
    );
}
'''
# Cross-check the failure with the real public function, without protocol or JSON.
OBSERVE = """use meter::{Meter, spend};
fn main() {
    let mut m = Meter { remaining: 3 };
    let before = m.remaining;
    let code = spend(&mut m, 4).unwrap_err();
    println!("{} {} {}", before, code, m.remaining);
}
"""


def git(ref):
    return subprocess.check_output(["git", "rev-parse", ref], text=True).strip()


def sha(buf):
    return hashlib.sha256(buf).hexdigest()


def save(name, data):
    buf = data if isinstance(data, bytes) else (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    with (OUT / name).open("xb") as stream:
        stream.write(buf)
        stream.flush()
        os.fsync(stream.fileno())


def run(cwd, *args, data=None, strict=True):
    return subprocess.run(args, cwd=cwd, env=ENV, input=data, capture_output=True, check=strict, timeout=300)


def adapter_digest(folder):
    lines = []
    for src in sorted(folder.rglob("*.rs")):
        lines.append(sha(src.read_bytes()) + "  " + src.relative_to(folder).as_posix() + "\n")
    return sha("".join(lines).encode())


def check_source():
    assert __debug__ and git("HEAD") == PRODUCT and git("HEAD^{tree}") == TREE
    assert git("v0.3.0^{commit}") == BASE
    assert os.environ["CARGO_NET_OFFLINE"] == "true"
    assert CLI.parent == Path(os.environ["RUNNER_TEMP"]) / "core-install/bin"
    assert b"x86_64-unknown-linux-gnu" in run(ROOT, "rustc", "-vV").stdout
    return sha(CLI.read_bytes())


def example(work):
    lab = Lab(work, CLI)
    lab.install(lab.grants())
    app = prepare(lab, 'starter')
    lib = app / "src/lib.rs"
    src = lib.read_text()
    mutation = "meter.remaining = 0; return Err(1);"
    assert src.count("return Err(1);") == 1
    assert mutation in (ROOT / "scripts/v04/m3/pairs.py").read_text()
    lib.write_text(src.replace("return Err(1);", mutation))
    runtime = app / "tests/runtime"
    runtime.mkdir()
    shutil.copyfile(ROOT / "crates/core-verify/src/adapter.rs", runtime / "adapter.rs")
    return app, lab.env


def independent(app):
    # Plain Cargo compilation. The two adapter builds use distinct target directories.
    result = run(app, "cargo", "test", "--frozen", "--no-run", "--test", "core_verify",
                 "--message-format=json")
    units = list(map(json.loads, result.stdout.splitlines()))
    [exe] = [r["executable"] for r in units if r.get("executable") and r["target"]["name"] == "core_verify"]
    # Let Cargo resolve all transitive dependencies, even with per-unit output dirs.
    import re
    import tomllib
    oracle = app.parent / "native-observer"
    oracle.mkdir(mode=0o700)
    assert app.name == "starter" and (oracle / "../starter").resolve() == app.resolve()
    (oracle / "Cargo.toml").write_text("""[workspace]
[package]
name = "native-observer"
version = "0.0.0"
edition = "2021"
publish = false
[dependencies]
meter = { path = "../starter", version = "=0.3.0" }
[[bin]]
name = "native-observer"
path = "oracle.rs"
""")
    (oracle / "oracle.rs").write_bytes(OBSERVE.encode())

    def cargo(stage, *args):
        result = run(oracle, "cargo", *args, strict=False)
        if result.returncode:
            # Retain codes, never raw stderr, paths, or subprocess credentials.
            codes = sorted(set(re.findall(rb'\bE[0-9]{4}\b', result.stdout + result.stderr)))
            save("observer-error.json", dict(stage=stage, case=app.parents[2].name,
                 exit=result.returncode, rustc_codes=[code.decode() for code in codes],
                 stdout_bytes=len(result.stdout), stderr_bytes=len(result.stderr)))
            raise SystemExit("OBSERVER_BUILD_FAILED " + stage)
        return result.stdout

    cargo("lock", "generate-lockfile", "--offline")
    locked = tomllib.loads((oracle / "Cargo.lock").read_text())["package"]
    [only] = [p for p in locked if p["name"] == "native-observer"]
    assert only["dependencies"] == ["meter"]
    locked.remove(only)
    assert locked == tomllib.loads((app / "Cargo.lock").read_text())["package"]
    raw = cargo("build", "build", "--frozen", "--bin", "native-observer", "--message-format=json")
    [observe] = [r["executable"] for r in map(json.loads, raw.splitlines())
                 if r.get("executable") and r["target"]["name"] == "native-observer"]
    triple = list(map(int, run(app, observe).stdout.split()))
    assert triple == [3, 1, 0]
    frame = run(app, exe, "--core-verify-v2", data=b"0 4\n", strict=False)
    return triple, frame


def probe(name, second, program):
    work = OUT.parent / ("public-" + name)
    global ENV
    app, ENV = example(work)
    tests = app / "tests"
    text = TEMPLATE.replace('"cap"', json.dumps(second))
    (tests / "core_verify.rs").write_text(text)
    binding = adapter_digest(tests)
    with (app / "Cargo.toml").open("a") as f:
        f.write(f'''
[[workspace.metadata.core.l2_bindings]]
symbol = "{SUBJECT}"
entry = "use_units"
package = "meter"
target = "core_verify"
tests_sha256 = "{binding}"
mode = "invariant"
protocol = 2
clauses = ["ensures (on_err , unchanged (meter))"]
''')
    save(name + ".toml", (app / "Cargo.toml").read_bytes())
    save(name + ".lib.rs", (app / "src/lib.rs").read_bytes())
    triple, raw = independent(app)
    save(name + ".wire", raw.stdout)
    save(name + ".rs", text.encode())
    assert sha(CLI.read_bytes()) == program
    cmd = ["cargo", "core", "verify", SUBJECT, "--seed", "7", "--mode", "invariant", *FLAGS]
    start = time.monotonic_ns()
    p = run(app, *cmd, strict=False)
    elapsed = (time.monotonic_ns() - start) // 1000
    # Preserve the unmodified public CLI response only if it contains no local paths or credentials.
    sensitive = [b"/home/", b"/tmp/", b"/Users/", b"/Volumes/", b"authorization", b"ghp_", b"ghs_",
                 str(ROOT).encode(), str(work).encode(), b"bearer "]
    if not any(t.lower() in p.stdout.lower() for t in sensitive):
        save(name + ".response.json", p.stdout)
    out = json.loads(p.stdout)
    # This is the public starter example only. Do not export private paths or Cargo logs.
    z = out.get("l2", {})
    fields = ["status", "scope", "mode", "reference_checked", "reason", "attempts",
              "clause_hits", "ids", "domain", "bounds", "observed_exits", "symbol", "seed"]
    row = dict(name=name, command=cmd, expected_no_bounded_pass=True, elapsed_us=elapsed,
               input=sha((app / "src/lib.rs").read_bytes()), target=sha(text.encode()),
               adapter=binding, manifest=sha((app / "Cargo.toml").read_bytes()),
               helper=sha((tests / "runtime/adapter.rs").read_bytes()), probe_exit=raw.returncode,
               before_error_after=triple, wire=sha(raw.stdout), response=sha(p.stdout), exit=p.returncode,
               strict=out.get("strict_exit_code"), status=out.get("status"), schema=out.get("schema"),
               l1=out.get("l1", {}).get("status"), root=out.get("roots", {}).get(SUBJECT, {}).get("evidence"),
               l2={k: z[k] for k in fields if k in z}, binary_after=sha(CLI.read_bytes()))
    if z.get("counterexample"):
        ce = z["counterexample"]
        row["failure"] = {k: ce["minimal"][k] for k in ("sequence", "failure")}
    save(name + ".json", row)
    print(name, "native", triple, "exit", p.returncode, row["status"], flush=True)
    assert row["binary_after"] == program
    assert row["schema"] == "core.agent.v3" and row["root"] == "verified"
    assert row["strict"] == p.returncode
    return row


def main():
    OUT.mkdir(mode=0o700)
    program = check_source()
    save("oracle.rs", OBSERVE.encode())
    save("source.json", dict(revision=PRODUCT, tree=TREE, release=BASE, preflight=program,
        orchestration=os.environ["GITHUB_SHA"], run=os.environ["GITHUB_RUN_ID"],
        runner=os.environ["RUNNER_OS"], host=platform.machine(), kernel=platform.release(),
        image=os.environ.get("ImageOS"), image_version=os.environ.get("ImageVersion"),
        filesystem=run(ROOT, "stat", "-f", "-c", "%T", OUT).stdout.decode().strip(),
        source=sha(Path(__file__).read_bytes()), phase="G0 public preflight", formal_locks=0,
        cargo=run(ROOT, "cargo", "-V").stdout.decode().strip(),
        rustc=run(ROOT, "rustc", "-vV").stdout.decode().splitlines(),
        generated=0, measured=0, reference=sha(OBSERVE.encode())))
    before = probe("unique", "cap", program)
    assert before["exit"] == 1 and before["status"] == "COUNTEREXAMPLE"
    assert before["failure"]["failure"]["root"]["rule"] == RULE
    assert before["failure"]["sequence"] == [{"op": 0, "args": [4]}]
    after = probe("collision", "meter", program)
    if after["exit"] == 0 or after["l2"].get("status") == "BOUNDED_PASS":
        save("decision.json", dict(status="HOLD", reason="ATOMICITY_FALSE_ACCEPT", gate="G3.4",
                                    stage="G0", committed_seeds=0, formal_locks=0, generated=0))
        raise SystemExit(2)
    assert before["input"] == after["input"] and before["helper"] == after["helper"]
    assert after["exit"] in (1, 2) and after["status"] in ("UNKNOWN", "COUNTEREXAMPLE")
    save("decision.json", dict(status="PUBLIC_CONTROL_OK", formal_locks=0, generated=0))


if __name__ == "__main__":
    main()
