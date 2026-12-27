"""Windows native channel timings. Instrument disposable source copies only."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import tempfile
import time

from check_session_parity import fixture, Lab, ROOT, sha

# Mutually exclusive markers in the instrumented parent. Nothing in the
# distributed executable depends on these markers. Flush only after cleanup.
MARKER = r'''
thread_local! {
    static PHASES: std::cell::RefCell<(std::time::Instant, Vec<(&'static str, u128)>)>
        = std::cell::RefCell::new((std::time::Instant::now(),Vec::with_capacity(20)));
}
fn m2_mark(name:&'static str) {
    PHASES.with(|v|{
        let mut v=v.borrow_mut();
        let elapsed=v.0.elapsed().as_nanos();
        if name=="begin" { v.1.clear(); } else { v.1.push((name,elapsed)); }
        if name=="cleanup" { eprintln!("M2_PHASES {}",serde_json::to_string(&v.1).unwrap()); }
        v.0=std::time::Instant::now();
    });
}
'''
SPAWN = r'''
        if cmd.get_args().next() == Some(std::ffi::OsStr::new("check")) {
            crate::m2_mark("configure");
            let child = cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
            crate::m2_mark("cargo_spawn");
            let result = child.wait_with_output();
            crate::m2_mark("cargo_wait_and_pipes");
            return result;
        }
        return cmd.output();
'''


def once(text, needle, value):
    assert text.count(needle) == 1, needle
    return text.replace(needle, value)


def instrument(src, file):
    if file == "main.rs":
        return src + MARKER
    if file == "timed.rs":
        return once(src, "return cmd.output();", SPAWN)
    if file == "build.rs":
        src = once(src, "let channel = Channel::open", 'crate::m2_mark("begin"); let channel = Channel::open')
        return once(src, "let mut built = BTreeSet::new();",
                    'crate::m2_mark("output"); let mut built = BTreeSet::new();')
    assert file == "native/windows.rs"
    for stmt, label in [
        ("let source = fs::read(", "prepare"),
        ("let mut dst = File::options()", "read_cli"),
        ("io::Write::write_all(&mut dst", "create_wrapper"),
        ("dst.sync_all()", "write_wrapper"),
        ("drop(dst);", "flush_wrapper"),
        ("let mut image = File::options()", "close_writer"),
        ("let mut actual = Vec::new();", "open_image"),
        ("owned.image = Some(image);", "read_compare"),
        ("if let Some(image) = self.image.take()", "artifact_match"),
    ]:
        src = once(src, stmt, f'crate::m2_mark("{label}"); ' + stmt)
    stmt = "let _ = fs::remove_dir(slot);\n        }"
    return once(src, stmt, stmt + '\n        crate::m2_mark("cleanup");')


def build(base):
    copy = base / "copy"
    src = "crates/cargo-core/src/"
    patched = set()
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "Cargo.toml", "Cargo.lock", "crates"],
                                    cwd=ROOT).decode().split("\0")[:-1]
    for name in paths:
        if "/tests/" in name or "/benches/" in name:
            continue
        target = copy / name
        target.parent.mkdir(exist_ok=True, parents=True)
        data = (ROOT / name).read_bytes()
        if name.startswith(src) and name[len(src):] in {"main.rs", "build.rs", "timed.rs", "native/windows.rs"}:
            data = instrument(data.decode().replace("\r\n", "\n"), name[len(src):]).encode()
            patched.add(name)
        target.write_bytes(data)
    assert len(patched) == 4
    out = base / "out"
    subprocess.run(["cargo", "build", "--frozen", "--release", "-p", "cargo-core"],
                   env=dict(os.environ, CARGO_TARGET_DIR=str(out)), cwd=copy, check=True)
    return out / "release/cargo-core.exe"


def measure(cli, app, env, mode):
    start = time.perf_counter_ns()
    p = subprocess.run([cli, "check", "--rules", "v0.6", "--json"], cwd=app,
                       env=dict(env, CORE_S_REUSE=mode), capture_output=True, timeout=120)
    duration = time.perf_counter_ns() - start
    report = json.loads(p.stdout)
    assert p.returncode == 0 and report["status"] == "PASS", (
        p.returncode, report["status"], [i["code"] for i in report["diagnostics"]])
    marks, = re.findall(rb"M2_PHASES (.*)", p.stderr)
    pairs = json.loads(marks)
    phases = dict(pairs)
    assert len(phases) == len(pairs) and phases["cargo_spawn"] and phases["cargo_wait_and_pipes"]
    assert 0 < sum(phases.values()) <= duration
    return report, dict(wall=duration, phases=phases)


def probe(base, cli, runs):
    lab = Lab(base / "lab", cli)
    records = {}
    for case in ("starter", "concrete"):
        app, _, original, changed = fixture(lab, case)
        src = app / "src/lib.rs"
        warm, _ = measure(cli, app, lab.env, "off")
        assert measure(cli, app, lab.env, "off")[0] == warm
        samples = []
        expected = None
        for _ in range(runs):
            src.write_bytes(changed)
            doc, sample = measure(cli, app, lab.env, "off")
            if expected is None:
                expected = doc
            assert doc == expected and doc["snapshot"] != warm["snapshot"]
            samples.append(sample)
            src.write_bytes(original)
            assert measure(cli, app, lab.env, "off")[0] == warm
        records[case] = samples
        summarize(case, samples)
    return records


def summarize(case, samples):
    def ms(values):
        return round(median(values) / 1e6, 3)

    stages = {k: ms([s["phases"][k] for s in samples]) for k in samples[0]["phases"]}
    outside = ms([sum(v for k, v in s["phases"].items() if not k.startswith("cargo_")) for s in samples])
    print("Windows ms", case, "n", len(samples), "channel excluding Cargo", outside,
          json.dumps(stages, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    opt = parser.parse_args()
    assert os.name == "nt" and __debug__
    os.environ["CARGO_NET_OFFLINE"] = "true"
    with tempfile.TemporaryDirectory(prefix="m2w-") as folder:
        base = Path(folder).resolve()
        cli = build(base)
        data = dict(unit="ns", instrumented_sha256=sha(cli.read_bytes()), rows=probe(base, cli, 6))
    opt.out.parent.mkdir(parents=True, exist_ok=True)
    with opt.out.open("x", encoding="utf-8") as out:
        json.dump(data, out, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
