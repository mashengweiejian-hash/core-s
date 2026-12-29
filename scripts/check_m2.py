"""Offline G2 admission, invalidation and full-path controls on disposable public inputs."""
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from check_session import denied, gate, gone, lease, replace_image, stage
from check_session_parity import same, stale
from session_client import Client, RpcError

TOTAL = Counter()
ROOT = "meter::spend"
STALE = -32001
LABEL = "prepare"


def trace(name):
    global LABEL
    LABEL = name
    print("G2", name, flush=True)


@contextmanager
def modified(path, data, *, fixed_time=False):
    original = path.read_bytes() if path.exists() else None
    if fixed_time:
        old = path.stat()
        assert len(data) == len(original) and data != original
    try:
        path.write_bytes(data)
        if fixed_time:
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
            assert path.stat().st_mtime_ns == old.st_mtime_ns
        yield
    finally:
        if original is None:
            path.unlink()
        else:
            path.write_bytes(original)


def cli(app, env, rule, *, cold):
    command = [shutil.which("cargo-core", path=env["PATH"]), "check", "--json", "--rules", rule]
    clean = dict(env)
    clean.pop("CORE_S_MEASURE", None)
    if cold:
        command.append("--cold")
        clean["CORE_S_REUSE"] = "off"
    p = subprocess.run(command, cwd=app, env=clean, capture_output=True, timeout=180)
    body = json.loads(p.stdout)
    assert body["schema"] == "core.agent.v1" and body["command"] == "check"
    assert p.returncode in range(4)
    assert body["status"] == ("PASS", "REJECT", "UNKNOWN", "ERROR")[p.returncode]
    return p.returncode, body


def check(app, env, c, ws, rc=0):
    key = c.begin(ws)
    result = c.wait(key)
    body = ws.render(key, result)
    assert rc == result["exit_code"], (LABEL, rc, result["exit_code"])
    calls = result["measure"]["calls"]
    assert calls["check"] == 1, "missing or repeated cargo check"
    TOTAL.update({"formal_" + name: calls[name] for name in ("metadata", "tools", "cli", "check")})
    for item, full in (("metadata", 3), ("tools", 3), ("cli", 1)):
        TOTAL["reduced_" + item] += int(calls[item] < full)
    expected, doc = cli(app, env, ws.scope["rules"], cold=True)
    assert expected == rc
    same(body, doc, LABEL)
    TOTAL["service_cold"] += 1
    return body


def unbound(app, env, c, ws, reasons):
    # Invalid build inputs can have no bound report. Compare the ordinary
    # CLI's complete error with cold, and separately assert no RPC publication.
    denied([STALE, -32004], c.check, ws)
    assert ws.visible is None
    rc, doc = cli(app, env, ws.scope["rules"], cold=True)
    status, current = cli(app, env, ws.scope["rules"], cold=False)
    assert status == rc and rc in (2, 3)
    same(doc, current, LABEL)
    assert set(reasons).intersection(d["reason"] for d in doc["diagnostics"])
    TOTAL["blocked_cli_cold"] += 1


def chain(app, env, c, ws, name, edit, *, rc=0, reasons=(), same_id=False):
    trace(name)
    a = check(app, env, c, ws)
    scope = ws.scope
    with edit:
        # No invalidate yet. Detect the missed watcher event in both readers.
        stale(c, ws.scope, a["snapshot"], ROOT)
        c.invalidate(ws)
        if reasons:
            unbound(app, env, c, ws, reasons)
        else:
            b = check(app, env, c, ws, rc)
            assert (a["snapshot"] == b["snapshot"]) == same_id
    c.invalidate(ws)
    restored = check(app, env, c, ws)
    same(a, restored, name)
    stale(c, scope, a["snapshot"], ROOT)
    TOTAL["chains"] += 1


@contextmanager
def redirected(directory, dst):
    original = directory.with_name(directory.name + "-saved")
    directory.rename(original)
    try:
        if os.name == "nt":
            p = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", directory, dst],
                               capture_output=True)
            assert p.returncode == 0
        else:
            directory.symlink_to(dst, target_is_directory=True)
        try:
            assert directory.samefile(dst)
            yield
        finally:
            if os.name == "nt":
                directory.rmdir()
            else:
                directory.unlink()
    finally:
        original.rename(directory)


def workspace(base, app, env):
    manifest, lock = app / "Cargo.toml", app / "Cargo.lock"
    source = app / "src/lib.rs"
    original = source.read_bytes()
    real_sdk = base / "crates"
    other_sdk = base / "alt-sdk"
    shutil.copytree(real_sdk, other_sdk)
    admin = app.parent / ".cargo"
    admin.mkdir()
    with Client(base, env) as c:
        ws = c.open(app, rules="v0.8")

        def test(name, edit, **kwargs):
            chain(app, env, c, ws, name, edit, **kwargs)

        test("manifest-feature", modified(manifest, manifest.read_bytes() +
                                         b'\n[features]\ndefault = ["guard"]\nguard = []\n'))
        test("lock", modified(lock, lock.read_bytes() + b"\n# edited\n"))
        test("ancestor-config", modified(admin / "config.toml", b"[net]\noffline = true\n"), reasons=["UNVERIFIED_COMPILER_CONFIG"])
        test("dependency-path", modified(manifest, manifest.read_bytes().replace(
             b"../../crates/", b"../../alt-sdk/")))
        # A new member with no lock entry must never compile against the old graph.
        member = app / "extra"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_bytes(
            b'[package]\nname = "extra"\nversion = "0.1.0"\nedition = "2021"\npublish = false\n')
        (member / "src/lib.rs").write_bytes(b"pub fn value() -> u8 { 1 }\n")
        c.invalidate(ws)
        test("member-add-remove", modified(manifest, manifest.read_bytes().replace(
            b"[workspace]", b'[workspace]\nmembers = ["extra"]')), reasons=["CARGO_METADATA_OR_LOCK"])
        member.rename(base / "removed-member")
        c.invalidate(ws)
        test("auto-target", modified(app / "src/main.rs", b"fn main() {}\n"),
             reasons=["UNSUPPORTED_BUILD_TARGET"])
        test("source-violation", modified(source, original.replace(
            b"let next =", b"let _allocation = Box::new(amount); let next =")), rc=1)
        test("same-mtime-source", modified(source, original.replace(b"Ok(())", b"Ok(42)"),
                                          fixed_time=True), rc=1)
        include = app / "src/generated.txt"
        with modified(include, b"value-a"), modified(source, original +
                b'\npub const DATA: &str = include_str!("generated.txt");\n'):
            c.invalidate(ws)
            test("included-text", modified(include, b"value-b", fixed_time=True))
        c.invalidate(ws)
        sdk = real_sdk / "core-contracts/src/lib.rs"
        test("sdk", modified(sdk, sdk.read_bytes() + b"\n"), reasons=["MACRO_CONTENT_MISMATCH"])
        test("policy", modified(manifest, manifest.read_bytes() +
             b"\n[workspace.metadata.core]\nmixed = true\n"), reasons=["REQUIRES_CORE_AGENT_V3"])
        redirected_lib = other_sdk / "core-contracts/src/lib.rs"
        with modified(redirected_lib, redirected_lib.read_bytes() + b"\n"):
            test("dependency-link", redirected(real_sdk, other_sdk),
                 reasons=["UNTRUSTED_SDK_PATH", "MACRO_CONTENT_MISMATCH", "UNTRUSTED_MACRO"])

        trace("truncated-cache")
        a = check(app, env, c, ws)
        state, = (app / "target/core/v1").glob("*/state.json")
        intact = state.read_bytes()
        state.write_bytes(intact[:len(intact) // 2])
        repaired = check(app, env, c, ws)
        same(a, repaired, LABEL)
        change = json.loads(state.read_bytes())["payload"]["change"]
        assert change["read"] == "corrupt" and not change["reused"] and change["published"]
        assert ROOT in change["executed"]
        state.write_bytes(intact)
        same(a, check(app, env, c, ws), LABEL)
        TOTAL["chains"] += 1

        trace("rule-and-scope")
        denied([STALE], c.call, "check", {"scope": dict(ws.scope, policy="public")})
        denied([STALE], c.call, "check", {"scope": dict(ws.scope, rules="v1.0")})
        c.close(ws)
        older = c.open(app, rules="v1.0")
        b = check(app, env, c, older)
        assert b["snapshot"] != a["snapshot"] and b["rules"] == "v1.0"
        c.close(older)
        current = c.open(app, rules="v0.8")
        same(a, check(app, env, c, current), LABEL)
        stale(c, ws.scope, a["snapshot"], ROOT)
        TOTAL["chains"] += 1


def direct_pair(base, app, env):
    trace("direct-stable-without-compiler-override")
    assert "RUSTC" not in env
    with Client(base, env) as client:
        ws = client.open(app, rules="v0.8")
        first = check(app, env, client, ws)
        client.invalidate(ws)
        key = client.begin(ws)
        result = client.wait(key)
        same(ws.render(key, result), first, LABEL)
        assert result["measure"]["calls"] == dict(tools=0, cli=0, metadata=2, check=1)
        assert result["measure"]["reuse"]["tools"] == "hit"


def tool_identity(base, app, env):
    trace("tool-same-size-and-mtime")
    # Only this temporary proxy changes. Both variants forward every operation
    # to the same real Cargo, and add a distinct line to Cargo's -Vv output.
    tools = base / "tools"
    tools.mkdir()
    name = "cargo.exe" if os.name == "nt" else "cargo"
    current = tools / name
    original = env["CARGO"]
    assert original and Path(original).is_absolute()
    proxy = dict(env, CARGO=str(current), M2_REAL_CARGO=original)
    versions = []
    for marker in ("A", "B"):
        if os.name == "nt":
            # Avoid creating a script-based Windows command line. The proxy
            # receives exactly the OS argument vector and uses no shell.
            source = tools / "fixture.rs"
            source.write_text('''
fn main() {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    if args.len() == 1 && args[0] == "-Vv" {
        println!("probe: MARKER");
    }
    let result = std::process::Command::new(std::env::var_os("M2_REAL_CARGO").unwrap())
        .args(args).status().unwrap();
    std::process::exit(result.code().unwrap_or(3));
}
'''.replace("MARKER", marker), encoding="ascii")
            exe = tools / "fixture.exe"
            compiler = subprocess.run([str(Path(env["CARGO"]).with_name("rustc.exe" if os.name == "nt" else "rustc")), "--edition=2021", source, "-o", exe],
                                      cwd=tools, env=env, capture_output=True, timeout=90)
            assert compiler.returncode == 0, "temporary tool build"
            versions.append(exe.read_bytes())
        else:
            versions.append(('#!/bin/sh\nif [ "$1" = "-Vv" ]; then echo "probe: ' + marker +
                             '"; fi\nexec "$M2_REAL_CARGO" "$@"\n').encode())
    assert len(versions[0]) == len(versions[1]) and versions[0] != versions[1]
    current.write_bytes(versions[0])
    current.chmod(0o700)
    stamp = current.stat()
    with Client(base, proxy) as c:
        ws = c.open(app, rules="v0.8")
        a = check(app, proxy, c, ws)
        prior = a
        for index in (1, 0):
            new = tools / "next"
            new.write_bytes(versions[index])
            new.chmod(0o700)
            os.utime(new, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            os.replace(new, current)
            assert current.stat().st_mtime_ns == stamp.st_mtime_ns
            stale(c, ws.scope, prior["snapshot"], ROOT)
            c.invalidate(ws)
            prior = doc = check(app, proxy, c, ws)
            if index:
                assert doc["snapshot"] != a["snapshot"]
                b = doc
            else:
                same(doc, a, LABEL)
        TOTAL["chains"] += 1

    trace("path-reroute")
    # In the new process PATH resolves a different tool, with identical
    # version text to B. It must not adopt A from the shared workspace.
    other = base / "others"
    other.mkdir()
    (other / name).write_bytes(versions[1])
    (other / name).chmod(0o700)
    for folder, expected in ((tools, a), (other, b), (tools, a)):
        selection = dict(proxy, PATH=str(folder) + os.pathsep + env["PATH"])
        selection.pop("CARGO")
        with Client(base, selection) as c:
            same(check(app, selection, c, c.open(app, rules="v0.8")), expected, LABEL)
    TOTAL["chains"] += 1

    trace("toolchain-selection")
    # Name only a toolchain already selected by the host and keep rustup
    # pinned throughout. Never download or install a toolchain for this test.
    p = subprocess.run(["rustup", "show", "active-toolchain"], cwd=base, env=env,
                       capture_output=True, timeout=30)
    assert p.returncode == 0
    selected = p.stdout.decode().split()[0]
    pinned = dict(env, RUSTUP_TOOLCHAIN=selected)
    with Client(base, pinned) as c:
        ws = c.open(app, rules="v0.8")
        filename = app.parent / "rust-toolchain.toml"
        data = ('[toolchain]\nchannel = ' + json.dumps(selected) + '\n').encode()
        chain(app, pinned, c, ws, LABEL, modified(filename, data), reasons=["TOOLCHAIN_OVERRIDE"])
    if os.name != "nt":
        trace("loaded-cli-replacement")
        replace_image(base, app, env, rules="v0.8")


def environment(base, app, env):
    trace("environment-flags-and-cfg")
    # Client process environments are immutable. Reopen the identical root
    # with a changed environment, keeping the same on-disk proof cache.
    with Client(base, env) as c:
        original = check(app, env, c, c.open(app, rules="v0.8"))
    for key, value in (("RUSTFLAGS", "--cfg m2_probe"), ("RUSTC", "rustc"),
                       ("RUSTC", str(Path(env["CARGO"]).with_name("rustc.exe" if os.name == "nt" else "rustc"))),
                       ("RUSTC_WORKSPACE_WRAPPER", str(base / "missing-wrapper"))):
        variant = dict(env, **{key: value})
        with Client(base, variant) as c:
            unbound(app, variant, c, c.open(app, rules="v0.8"), ["UNVERIFIED_COMPILER_CONFIG"])
    with Client(base, env) as c:
        same(original, check(app, env, c, c.open(app, rules="v0.8")), LABEL)
    TOTAL["chains"] += 1

    version = subprocess.run([str(Path(env["CARGO"]).with_name("rustc.exe" if os.name == "nt" else "rustc")), "-vV"], cwd=base, env=env, capture_output=True, timeout=30)
    assert version.returncode == 0
    host, = [line.split()[1] for line in version.stdout.decode().splitlines() if line.startswith("host:")]
    for name, variant in (
        ("env-target", dict(env, CARGO_BUILD_TARGET=host)),
        ("env-wrapper", dict(env, RUSTC_WRAPPER=str(base / "missing-wrapper"))),
        ("env-feature", dict(env, RUSTFLAGS='--cfg feature="m2"')),
    ):
        trace(name)
        with Client(base, variant) as c:
            unbound(app, variant, c, c.open(app, rules="v0.8"), ["UNVERIFIED_COMPILER_CONFIG", "CARGO_METADATA_OR_LOCK"])
        with Client(base, env) as c:
            same(check(app, env, c, c.open(app, rules="v0.8")), original, LABEL)
        TOTAL["chains"] += 1


def races(base, app, env):
    trace("lock-contention")
    lease(base, app, env, rules="v0.8")
    source = app / "src/lib.rs"
    for phase in ("beforelock", "locked", "compile", "prepublish"):
        trace("race-" + phase)
        with gate(base, env, phase) as (client, reached, arm):
            ws = client.open(app, rules="v0.8")
            marker = arm.read_bytes()
            arm.unlink()
            check(app, env, client, ws)
            arm.write_bytes(marker)
            key = client.begin(ws)
            reached()
            if phase == "compile":
                child = int(arm.with_name("cargo-pid").read_text())
                assert child > 1
            # Do not notify the client or server of any of these edits.
            with modified(source, source.read_bytes() + b"\n// concurrent save\n"):
                arm.unlink()
                denied([STALE], client.finish, ws, key)
                assert not ws.visible and not ws.active
                if phase == "compile":
                    gone(child)
                current = check(app, env, client, ws)
            c_snapshot = current["snapshot"]
            stale(client, ws.scope, c_snapshot, ROOT)
            client.invalidate(ws)
            restored = check(app, env, client, ws)
            assert restored["snapshot"] != c_snapshot
        assert client.counters["published"] == 3
        TOTAL["race_refusals"] += 1


def run(base, debug):
    rustup = Path(os.environ.get("RUSTUP_HOME", Path.home() / ".rustup")).resolve(strict=True)
    env = dict(os.environ, CARGO_NET_OFFLINE="true", CORE_S_MEASURE="1",
               RUSTUP_HOME=str(rustup), RUSTUP_TOOLCHAIN="stable")
    for tool in ("cargo", "rustc"):
        p = subprocess.run(["rustup", "which", "--toolchain", "stable", tool], cwd=base,
                           env=env, capture_output=True, timeout=30)
        assert p.returncode == 0
        env[tool.upper()] = str(Path(p.stdout.decode().strip()).resolve(strict=True))
    for name in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER", "RUSTC_WRAPPER",
                 "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_TARGET", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(name, None)
    # Verify the installed pair but do not inject a compiler override.
    compiler = Path(env.pop("RUSTC"))
    assert compiler.parent == Path(env["CARGO"]).parent
    env["PATH"] = str(compiler.parent) + os.pathsep + env["PATH"]
    app = stage(base, "starter")
    direct_pair(base, app, env)
    tool_identity(base, app, env)
    workspace(base, app, env)
    environment(base, app, env)
    if debug:
        races(base, app, env)
    print("G2 controls", json.dumps(TOTAL, sort_keys=True), flush=True)


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in ([], ["--debug"]):
        raise SystemExit("usage: python3 -Bu scripts/check_m2.py [--debug]")
    try:
        with tempfile.TemporaryDirectory(prefix="g2-") as folder:
            run(Path(folder).resolve(), "--debug" in sys.argv)
    except Exception as failure:
        # Cloud diagnostics contain only public case names and source line
        # numbers. Never print paths, arguments, reports or environment values.
        tb = failure.__traceback__
        lines = []
        while tb:
            lines.append(tb.tb_lineno)
            tb = tb.tb_next
        print("G2 failure", LABEL, type(failure).__name__, lines,
              failure.code if isinstance(failure, RpcError) else "", flush=True)
        raise SystemExit(1) from None
