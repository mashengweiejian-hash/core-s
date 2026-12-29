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
    flush = 'if !crate::reuse::enabled("native") {'
    for stmt, label in [
        ("let source = fs::read(", "prepare"),
        ("let mut dst = File::options()", "read_cli"),
        ("io::Write::write_all(&mut dst", "create_wrapper"),
        (flush, "write_wrapper"),
        ("drop(dst);", "flush_wrapper"),
        ("let mut image = File::options()", "close_writer"),
        ("let mut actual = Vec::new();", "open_image"),
        ("owned.image = Some(image);", "read_compare"),
        ("if let Some(image) = self.image.take()", "artifact_match"),
    ]:
        src = once(src, stmt, f'crate::m2_mark("{label}"); ' + stmt)
    src = once(src, "dst.sync_all()", 'crate::m2_mark("sync_call"); dst.sync_all()')
    hold = r'''
        if let Some(marker) = std::env::var_os("M2_HOLD_IMAGE") {
            std::fs::File::create_new(marker).unwrap();
            let mut buf = [0_u8];
            std::io::Read::read_exact(&mut std::io::stdin(), &mut buf).unwrap();
            std::process::exit(3);
        }
    '''
    src = once(src, "owned.image = Some(image);", "owned.image = Some(image);" + hold)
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
    p = subprocess.run([cli, "check", "--rules", "v0.8", "--json"], cwd=app,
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
    sync = "sync_call" in phases
    assert sync == (mode == "off"), ("unexpected sync branch", mode)
    return report, dict(wall=duration, phases=phases, sync=sync)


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


def windows_controls(base, cli, mode):
    """All fault injection stays in the private, instrumented copy."""
    from e2e import stage
    from session_client import Client

    work = base / ("测试 通道 " + mode)
    env = dict(os.environ, CORE_S_REUSE=mode,
               PATH=str(cli.parent) + os.pathsep + os.environ["PATH"])
    env.pop("CARGO_TARGET_DIR", None)
    app = stage(work, "starter")
    report, _ = measure(cli, app, env, mode)
    key = report["snapshot"]
    native = app / "target/core/v1/native"
    slot = native / key
    assert not slot.exists()
    image = slot / "core-rustc.exe"
    ready = work / "ready"
    command = [cli, "check", "--rules", "v0.8", "--json"]
    proc = subprocess.Popen(command, cwd=app, env=dict(env, M2_HOLD_IMAGE=str(ready)),
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while not ready.exists():
            assert proc.poll() is None and time.monotonic() < deadline, "image pin not reached"
            time.sleep(.01)
        # No truncation or mutation even if the guard regresses.
        try:
            with image.open("r+b"):
                raise AssertionError("image not pinned against writers")
        except PermissionError:
            pass
        assert sha(image.read_bytes()) == sha(cli.read_bytes())
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=15)
        proc.stdin.close()
    assert proc.returncode != 0

    def signature(path):
        return sha(path.read_bytes()), path.stat().st_mtime_ns, path.stat().st_ino

    initial = signature(image)
    blocked = subprocess.run(command, cwd=app, env=env, capture_output=True, timeout=60)
    assert blocked.returncode == 2 and json.loads(blocked.stdout)["status"] == "UNKNOWN"
    assert signature(image) == initial

    # Service must not touch the failed CLI image or either abandoned
    # session image, even on the exact same input and snapshot.
    unused = []
    for index in (0, 1):
        other = native / (key + f"-s{index}") / "core-rustc.exe"
        other.parent.mkdir()
        other.write_bytes(b"stranded")
        unused.append((other, signature(other)))
    with Client(work, env) as c:
        ws = c.open(app, rules="v0.8")
        assert c.check(ws) == report
    assert signature(image) == initial
    assert all(signature(file) == before for file, before in unused)
    assert not (native / (key + "-s2")).exists()

    # Actual dispatch via an extended-length absolute path. Check compiler
    # output, status, quoting, non-ASCII arguments and rejection of wrong drivers.
    folder = work / ("long-" + "x" * 120) / ("long-" + "z" * 120)
    assert folder.drive.endswith(":") and len(str(folder)) > 260
    extended = Path("\\\\?\\" + str(folder))
    extended.mkdir(parents=True)
    try:
        # Name the image explicitly for CreateProcessW. Parsing argv[0] out
        # of a command line alone is subject to the MAX_PATH module limit.
        wrapper = extended / "core-rustc.exe"
        shutil.copy2(cli, wrapper)
        assert len(str(wrapper)) > 260 and sha(wrapper.read_bytes()) == sha(cli.read_bytes())
        driver = Path(shutil.which("rustc.exe", path=env["PATH"])).absolute()
        run_env = dict(env, CORE_S_WRAPPER_DRIVER=str(driver), RUSTC=str(driver))

        def dispatch(*args):
            return subprocess.run([wrapper, *args], executable=str(wrapper),
                                  env=run_env, capture_output=True, timeout=30)

        for args, ok in [(["--print", "cfg", "--cfg", 'witness="a b 测试"'], True),
                         (["--not-a-core-flag"], False)]:
            direct = subprocess.run([driver, *args], env=run_env, capture_output=True, timeout=30)
            via = dispatch(driver, *args)
            assert (direct.returncode == 0) == ok
            assert (direct.returncode, direct.stdout, direct.stderr) == (via.returncode, via.stdout, via.stderr)
        wrong = dispatch(extended / "other.exe")
        assert wrong.returncode == 3 and not wrong.stdout
    finally:
        shutil.rmtree(extended)
    print("Windows controls", mode, "unicode + spaces, pinned writer, interrupted slot,",
          "two abandoned slots preserved, session recovery, long path dispatch", flush=True)
    return dict(unicode_space=True, pinned=True, interrupted=True, refused=True,
                abandoned=2, restored=True, long_dispatch_chars=len(str(folder)))


def paired(base, cli):
    from itertools import permutations
    lab = Lab(base / "comparison", cli)
    records = {}
    for case in ("starter", "concrete"):
        app, _, original, changed = fixture(lab, case)
        src = app / "src/lib.rs"
        warm, _ = measure(cli, app, lab.env, "off")
        assert measure(cli, app, lab.env, "native")[0] == warm
        samples = {"off": [], "native": [], "all": []}
        expected = None
        # Counterbalance the three modes. The channel-only comparison uses
        # the same executable and identical source epochs on each branch.
        for i, order in enumerate(permutations(samples)):
            for mode in order:
                src.write_bytes(changed)
                doc, sample = measure(cli, app, lab.env, mode)
                if expected is None:
                    expected = doc
                assert doc == expected and doc["snapshot"] != warm["snapshot"]
                samples[mode].append(dict(sample, index=i, position=order.index(mode)))
                src.write_bytes(original)
                assert measure(cli, app, lab.env, mode)[0] == warm
        records[case] = samples
        for mode, rows in samples.items():
            summarize(case + "/" + mode, rows)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    opt = parser.parse_args()
    assert os.name == "nt" and __debug__
    os.environ["CARGO_NET_OFFLINE"] = "true"
    with tempfile.TemporaryDirectory(prefix="m2w-") as folder:
        base = Path(folder).resolve()
        cli = build(base)
        data = dict(unit="ns", instrumented_sha256=sha(cli.read_bytes()))
        if opt.probe:
            data["rows"] = probe(base, cli, 6)
        else:
            data["rows"] = paired(base, cli)
            data["controls"] = {mode: windows_controls(base, cli, mode)
                                for mode in ("off", "native", "all")}
    opt.out.parent.mkdir(parents=True, exist_ok=True)
    with opt.out.open("x", encoding="utf-8") as out:
        json.dump(data, out, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
