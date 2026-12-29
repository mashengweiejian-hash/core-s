"""Offline core.session.v1 conformance. Debug builds also run real phase barriers."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from e2e import stage
from session_client import Client, LIMIT, PROTOCOL, RpcError, Workspace, frame, read_frame, request

INIT = request(0, "initialize", {"protocol": PROTOCOL})
CHECK = ("admission", "queued", "locked", "compile", "snapshot", "commit", "prepublish", "postpublish")
TOTAL = Counter()


def denied(codes, f, *args, **kwargs):
    try:
        f(*args, **kwargs)
    except RpcError as e:
        assert e.code in codes, (f.__name__, e.code, codes)
        return
    raise AssertionError(("guard failed", f.__name__, codes))


def expect_pass(report):
    # Retain machine categories in CI, never the raw report or command line.
    def codes(value):
        if isinstance(value, dict):
            for key, leaf in value.items():
                if key in ("code", "reason", "kind", "status", "category") and isinstance(leaf, str):
                    if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", leaf):
                        yield leaf
                yield from codes(leaf)
        elif isinstance(value, list):
            for item in value:
                yield from codes(item)
    assert report["status"] == "PASS", sorted(set(codes(report)))


def wire(cwd, env):
    """Use the real pipes, without the reference client's normal validation."""
    cli = shutil.which("cargo-core", path=env["PATH"])

    def exchange(data, rc=0):
        proc = subprocess.run([cli, "core", "serve", "--stdio"], cwd=cwd, env=env,
                              input=data, capture_output=True, timeout=30)
        assert proc.returncode == rc and str(cwd).encode() not in proc.stderr
        stream = BytesIO(proc.stdout)
        messages = []
        while (msg := read_frame(stream)) is not None:
            messages.append(msg)
        return messages

    # Every invalid body occupies exactly one bounded frame, even when glued
    # directly to the next valid frame. No invalid body may start a check.
    bad = [frame(b"{"), frame(b"\xff"), frame(b'{"jsonrpc":"1.0","method":"check","params":{},"id":0}')]
    ipc = exchange(b"".join(bad) + INIT + INIT)
    assert [r["error"]["code"] for r in ipc[:3]] == [-32700, -32700, -32600]
    assert len(ipc) == 5 and ipc[3]["result"]["protocol"] == PROTOCOL
    assert ipc[4]["id"] is None and ipc[4]["error"]["code"] == -32600
    for corrupt in (b"Content-Len", INIT[:-1], b"Content-Length: %d\r\n\r\n" % (LIMIT + 1) + INIT,
                    b"Content-Length: 1\r\nContent-Length: 1\r\n\r\nx" + INIT):
        assert all("error" in msg for msg in exchange(corrupt, 3))

    c = Client(cwd, env)
    try:
        for byte in INIT:
            c.p.stdin.write(bytes([byte]))
            c.p.stdin.flush()
        epoch = c.inbox.get(timeout=10)["result"]["epoch"]
        key = epoch + ":1"
        req = request(key, "unknown", {"value": "多字节"})
        c.p.stdin.write(req + req + request(epoch + ":2", "shutdown", {}))
        c.p.stdin.flush()
        first, dup, last = [c.inbox.get(timeout=10) for _ in range(3)]
        assert first["id"] == key and first["error"]["code"] == -32601
        assert dup["id"] is None and dup["error"]["code"] == -32600
        assert last["result"]["counters"]["executed"] == 0
        assert c.p.wait(timeout=10) == 0 and c.inbox.get(timeout=5) is None
        assert c.p.stderr.read() == b""
    finally:
        c.stop()
    print("wire: UTF-8 split/glued, invalid body/version/id, truncated/oversized/ambiguous frames", flush=True)


@contextmanager
def session(cwd, env, *, interrupted=False):
    c = Client(cwd, env)
    if interrupted:
        try:
            yield c.__enter__()
        finally:
            c.stop()
            TOTAL["disconnected"] += 1
    else:
        with c:
            yield c
        TOTAL.update(c.counters)
        TOTAL["sessions"] += 1
        print("shutdown", json.dumps(c.counters, sort_keys=True), flush=True)


def tamper(ws, key, result):
    # Delay or modify each identity independently while the check is still live.
    def reject(bad):
        clone = Workspace(deepcopy(ws.scope), ws.alive)
        clone.active = deepcopy(ws.active)
        denied([-32001], clone.render, key, bad)
        assert clone.visible is None

    for field in ws.scope:
        bad = deepcopy(result)
        bad["scope"][field] = None
        reject(bad)
    reject(dict(result, snapshot="s_" + "0" * 64))
    reject(dict(result, exit_code=1))
    denied([-32001], ws.render, key + "0", result)


def workspaces(parent, app, sibling, env):
    # Even an inherited shared target must not share writes between roots.
    shared = parent / "shared"
    with session(parent, dict(env, CARGO_TARGET_DIR=str(shared))) as c:
        denied([-32002], c.call, "open", dict(root=str(app), trusted=False))
        ws = c.open(app)
        denied([-32002], c.open, app)
        denied([-32002], c.open, app, rules="v1.0")
        other = c.open(sibling, rules="v1.0")
        assert ws.scope["workspace"] != other.scope["workspace"]
        for key, value in [("policy", "other"), ("rules", "v1.0"), ("build", "other"),
                           ("generation", 1), ("trusted", False), ("documents", {"src/lib.rs": 1})]:
            denied([-32001, -32602, -32002], c.call, "check", dict(scope=dict(ws.scope, **{key: value})))

        first, second = c.begin(ws), c.begin(other)
        assert c.finish(other, second)["status"] == "PASS"
        raw = c.wait(first)
        tamper(ws, first, raw)
        assert ws.render(first, raw)["status"] == "PASS"
        denied([-32001], ws.render, first, raw)
        assert ws.visible["snapshot"] != other.visible["snapshot"]
        assert not shared.exists()
        for root in (app, sibling):
            assert list((root / "target/core/v1").glob("*/state.json"))

        if os.name == "nt":
            native = app / "target/core/v1/native"
            original_slot = native / ws.visible["snapshot"]
            sentinels = []
            for i in (0, 1):
                slot = native / (ws.visible["snapshot"] + f"-s{i}")
                slot.mkdir()
                file = slot / "core-rustc.exe"
                file.write_bytes(b"stranded")
                sentinels.append(file)
            expect_pass(c.check(ws))
            assert not original_slot.exists() and all(f.read_bytes() == b"stranded" for f in sentinels)
            print("isolated Windows wrapper slots: two stranded images preserved", flush=True)

        # Restore exactly the original A bytes before delivering generation A0.
        old = c.begin(ws)
        delayed = c.wait(old)
        src = app / "src/lib.rs"
        original = src.read_bytes()
        src.write_bytes(original + b"\n")
        c.invalidate(ws, saved=False)
        assert ws.visible is None
        denied([-32001], c.call, "check", dict(scope=ws.scope))
        src.write_bytes(original)
        c.invalidate(ws)
        latest = c.check(ws)
        assert latest["snapshot"] == delayed["snapshot"]
        denied([-32001], ws.render, old, delayed)
        assert ws.visible == latest and other.visible["status"] == "PASS"
        c.close(ws)
        assert ws.visible is None and other.visible["status"] == "PASS"
        denied([-32001], c.call, "check", dict(scope=ws.scope))
        nested = sibling / "nested"
        nested.mkdir()
        for file in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(sibling / file, nested / file)
        denied([-32002], c.open, nested)
        alias = parent / "alias"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", alias, sibling],
                           stdout=subprocess.DEVNULL, check=True)
        else:
            alias.symlink_to(sibling, target_is_directory=True)
        denied([-32002, -32602], c.call, "open", dict(root=str(alias), trusted=True))
        c.close(other)
    assert c.counters["executed"] == 4 + int(os.name == "nt") and c.counters["merged"] == 0
    print("two roots: same package, shared target, altered scope, nested root, alias, A-B-A", flush=True)


@contextmanager
def gate(cwd, env, phase, *, interrupted=False):
    with tempfile.TemporaryDirectory(dir=cwd) as name:
        barrier = Path(name).resolve()
        arm, hit = barrier / "arm", barrier / "hit"
        arm.write_text(phase, encoding="ascii")
        env = dict(env, CORE_SESSION_TEST_BARRIER=str(barrier))

        def reached():
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if c.p.poll() is not None:
                    break
                if hit.exists() and (text := hit.read_text().strip()):
                    return int(text)
                time.sleep(0.01)
            raise AssertionError(("barrier not reached", phase))

        with session(cwd, env, interrupted=interrupted) as c:
            try:
                yield c, reached, arm
            finally:
                arm.unlink(missing_ok=True)


def gone(pid):
    """Check process identity by the controlled worker's own fresh PID only."""
    if os.name == "nt":
        import ctypes
        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.OpenProcess.restype = ctypes.c_void_p
        handle = lib.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            assert ctypes.get_last_error() == 87  # process already removed
            return
        try:
            assert lib.WaitForSingleObject(ctypes.c_void_p(handle), 5000) == 0
        finally:
            lib.CloseHandle(ctypes.c_void_p(handle))
        return
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    raise AssertionError("worker remains after shutdown")


def merge(cwd, app, env):
    with gate(cwd, env, "compile") as (c, reached, arm):
        ws = c.open(app)
        assert c.limits["subscribers"] == 8
        first = c.begin(ws)
        reached()
        rest = [c.begin(ws) for _ in range(7)]
        denied([-32003], c.finish, ws, c.begin(ws))
        # Saturation covers reservations, too. Cancellation of an admitted
        # subscriber is a separate case from cancellation during input scans.
        while not all(any(e["request"] == k and e["status"] == "MERGED" for e in c.events) for k in rest):
            c.pump()
        assert c.cancel(ws, first)["status"] == "STALE"
        denied([-32800], c.finish, ws, first)
        for key in rest[:-1]:
            assert c.cancel(ws, key)["status"] == "STALE"
            denied([-32800], c.finish, ws, key)
        assert ws.visible is None
        arm.unlink()
        assert c.finish(ws, rest[-1])["status"] == "PASS"

        def progress(key):
            return [msg["status"] for msg in c.events if msg["request"] == key]

        assert all(e["scope"] == ws.scope for e in c.events)
        assert progress(first) == ["QUEUED", "CHECKING"]
        assert all(progress(k) == ["MERGED"] for k in rest)
    counts = c.counters
    assert counts["executed"] == counts["rejected"] == counts["published"] == 1
    assert counts["merged"] == counts["cancelled"] == 7
    with gate(cwd, env, "queued") as (c, reached, arm):
        ws = c.open(app)
        first = c.begin(ws)
        reached()
        second = c.begin(ws)
        while not any(e["status"] == "MERGED" and e["request"] == second for e in c.events):
            c.pump()
        arm.unlink()
        view = c.finish(ws, second)
        assert view["status"] == "PASS" and c.finish(ws, first) == view
    assert c.counters["executed"] == c.counters["merged"] == 1
    assert c.counters["published"] == 2
    with gate(cwd, env, "locked") as (c, reached, arm):
        ws = c.open(app)
        first = c.begin(ws)
        pid = reached()
        last = c.begin(ws)
        while not any(e["request"] == last and e["status"] == "MERGED" for e in c.events):
            c.pump()
        assert c.cancel(ws)["status"] == "STALE"
        for key in (first, last):
            denied([-32800], c.finish, ws, key)
        assert ws.visible is None
    gone(pid)
    assert c.counters["cancelled"] == 2 and c.counters["published"] == 0
    print("merge: 8 live, 9th busy, 7 individually cancelled, final subscriber passed, group stopped", flush=True)


def replace_image(cwd, app, env, *, rules=None):
    # Unix permits atomic replacement of a running executable. Even a
    # same-length, same-mtime copy has a new identity and requires restart.
    with tempfile.TemporaryDirectory(dir=cwd) as directory:
        path = Path(directory) / "cargo-core"
        shutil.copy2(shutil.which("cargo-core", path=env["PATH"]), path)
        replacement = path.with_suffix(".new")
        shutil.copy2(path, replacement)
        with session(cwd, dict(env, PATH=directory + os.pathsep + env["PATH"])) as c:
            ws = c.open(app, rules=rules)
            expect_pass(c.check(ws))
            os.replace(replacement, path)
            denied([-32001], c.lookup, ws, "query", "meter::spend")
            denied([-32001], c.check, ws)
            assert ws.visible is None
        assert c.counters["executed"] == 1 and c.counters["published"] == 1
        print("CLI replaced during session: query and check refused", flush=True)


def silent_edit(cwd, app, env):
    """A missed file event must not allow a stale merge or a stale publish."""
    src = app / "src/lib.rs"
    original = src.read_bytes()
    try:
        for phase in ("queued", "prepublish"):
            with gate(cwd, env, phase) as (c, reached, arm):
                ws = c.open(app)
                first = c.begin(ws)
                reached()
                src.write_bytes(original + b"\n")
                if phase == "queued":
                    denied([-32001], c.finish, ws, c.begin(ws))
                arm.unlink()
                denied([-32001], c.finish, ws, first)
                assert ws.visible is None
            assert c.counters["published"] == c.counters["merged"] == 0
            src.write_bytes(original)
    finally:
        if src.read_bytes() != original:
            src.write_bytes(original)
    print("missed input notification: stale merge + final stale publication denied", flush=True)


def lease(cwd, app, env, *, rules=None):
    # The second writer cannot replace the first writer's lock on cancellation.
    with gate(cwd, env, "locked") as (holder, entered, arm):
        root = holder.open(app, rules=rules)
        first = holder.begin(root)
        entered()
        lock, = (app / "target/core/v1").glob("*/writer.lock")
        inode = lock.stat().st_ino
        with session(cwd, env) as waiter:
            pending = waiter.open(app, rules=rules)
            other = waiter.begin(pending)
            while not any(e["status"] == "CHECKING" for e in waiter.events):
                waiter.pump()
            waiter.cancel(pending)
            denied([-32800], waiter.finish, pending, other)
        assert inode == lock.stat().st_ino
        arm.unlink()
        assert holder.finish(root, first)["status"] == "PASS"
    print("writer lease survives cancellation in a different process", flush=True)


def inject(cwd, app, env, phase, action):
    delayed = phase == "postpublish"
    with gate(cwd, env, phase, interrupted=action == "disconnect") as (c, reached, arm):
        ws = c.open(app)
        key = c.begin(ws)
        pid = reached()
        if phase == "compile":
            cargo_pid = int(arm.with_name("cargo-pid").read_text())
            assert cargo_pid > 1 and cargo_pid != pid
        if delayed:
            # Received in the transport, not yet accepted for display.
            reply = c.wait(key)
            expect_pass(reply["report"])
            assert ws.visible is None
            arm.unlink()

        if action == "disconnect":
            c.retire()
            c.p.stdin.close()
            assert c.p.wait(timeout=15) == 0
        elif action == "cancel":
            try:
                c.cancel(ws, key)
            except RpcError as exc:
                assert delayed and exc.code in (-32001, -32602)
        elif action == "revoke":
            c.close(ws)
        else:
            c.invalidate(ws, saved=action != "edit")

        assert ws.visible is None and not ws.active
        if action != "disconnect":
            if not delayed:
                arm.unlink()
            if action == "reorder":
                # Delay processing of the old terminal response until a
                # later saved generation is already visible.
                newest = c.check(ws)
                expect_pass(newest)
            if delayed:
                denied([-32001], ws.render, key, reply)
            else:
                denied([-32001, -32800], c.finish, ws, key)
            assert ws.visible == (newest if action == "reorder" else None)
    if pid != c.p.pid:
        gone(pid)
    if phase == "compile":
        gone(cargo_pid)
    if action != "disconnect":
        assert c.counters["published"] == int(delayed) + int(action == "reorder")


def crash(cwd, app, env, phase):
    with gate(cwd, env, phase, interrupted=True) as (c, reached, arm):
        ws = c.open(app)
        key = c.begin(ws)
        pid = reached()
        if phase == "commit":
            assert pid > 1 and pid != c.p.pid
            state, = (app / "target/core/v1").glob("*/state.json")
            pending = json.loads(state.read_bytes())
            assert pending["status"] == "pending"
            durable, = state.parent.glob(f"stage-{pid}-*.tmp")
            staged = json.loads(durable.read_bytes())
            assert staged["payload"]["snapshot"] == pending["snapshot"]
            stage_file = state.with_name(f"stage-{pid}-1.tmp")
            with stage_file.open("xb") as f:
                f.write(b'{"payload":{"status":"PASS"')
            # This PID was written by the suspended child in this fresh gate.
            os.kill(pid, 9)
            denied([-32004, -32001], c.finish, ws, key)
            gone(pid)
            assert json.loads(state.read_bytes()) == pending and ws.visible is None
        else:
            if phase == "postpublish":
                assert c.finish(ws, key)["status"] == "PASS"
            c.p.kill()
            c.p.wait(timeout=10)
            try:
                while True:
                    c.pump()
            except EOFError:
                assert ws.visible is None
            assert c.p.returncode != 0
        c.retire()
        assert ws.visible is None
    with session(cwd, env) as fresh:
        assert fresh.epoch != c.epoch
        current = fresh.open(app)
        assert current.scope["workspace"] != ws.scope["workspace"]
        denied([-32001], fresh.call, "check", dict(scope=ws.scope))
        fresh.p.stdin.write(request(key, "check", dict(scope=current.scope)))
        fresh.p.stdin.flush()
        reply = fresh.inbox.get(timeout=10)
        assert reply["id"] is None and reply["error"]["code"] == -32600
        assert current.visible is None
        checked = fresh.check(current)
        assert checked["status"] == "PASS"
        if phase == "commit":
            recovered = json.loads(state.read_bytes())["payload"]
            assert recovered["status"] == "PASS" and recovered["snapshot"] == checked["snapshot"]
            assert recovered["change"]["read"] == "interrupted"
            assert json.loads(durable.read_bytes()) == staged
            assert stage_file.read_bytes() == b'{"payload":{"status":"PASS"'
    assert fresh.counters["executed"] == 1
    print("fresh epoch after crash", phase, flush=True)


def main(parent, debug):
    env = dict(os.environ, CARGO_NET_OFFLINE="true")
    for name in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER"):
        env.pop(name, None)
    wire(parent, env)
    app = stage(parent / "a", "starter")
    sibling = stage(parent / "b", "starter")
    workspaces(parent, app, sibling, env)
    if os.name == "posix":
        replace_image(parent, app, env)
    if debug:
        merge(parent, app, env)
        silent_edit(parent, app, env)
        lease(parent, app, env)
        actions = ("edit", "save", "cancel", "revoke", "reorder", "disconnect")
        for phase in CHECK:
            for action in actions:
                print("inject", phase, action, flush=True)
                inject(parent, app, env, phase, action)
        print("controlled races", len(CHECK) * len(actions), flush=True)
        for phase in ("commit", "prepublish", "postpublish"):
            crash(parent, app, env, phase)
    print("session totals (disconnections excluded from server counters)",
          json.dumps(TOTAL, sort_keys=True), flush=True)


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in ([], ["--debug"]):
        raise SystemExit("usage: python3 -Bu scripts/check_session.py [--debug]")
    with tempfile.TemporaryDirectory(prefix="session-") as temp:
        main(Path(temp).resolve(), "--debug" in sys.argv)
