"""G1 development probes. Run with a real installed cargo-core in disposable projects."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import shutil
import time
import tempfile
from e2e import Trial, require


def redirect(path, to):
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", path, to], check=True)
    else:
        path.symlink_to(to, target_is_directory=True)


def unlink_redirect(path):
    if os.name == "nt":
        path.rmdir()
    else:
        path.unlink()


def windows_busy(t, state):
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    before = state.read_bytes()
    handle = create(str(state), 0x80000000, 1, None, 3, 0, None)  # no delete sharing
    require(handle != ctypes.c_void_p(-1).value, "could not hold evidence")
    try:
        doc = t.core("query", t.symbol, rc=3)
        require("result" not in doc and state.read_bytes() == before, "partial generation")
    finally:
        api.CloseHandle(handle)
    t.core("check")


def killed_writer(t, state, native):
    """Block our own checker after the tombstone and before it launches Cargo."""
    if os.name == "nt":
        import msvcrt
        guard = os.open(native.parent / "native.lock", os.O_RDWR)
        msvcrt.locking(guard, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        guard = os.open(native, os.O_RDONLY)
        fcntl.flock(guard, fcntl.LOCK_EX)
    try:
        previous_size = state.stat().st_size
        proc = subprocess.Popen([shutil.which("cargo-core"), "check", "--json"],
                                cwd=t.work, env=t.env, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 60
            # A read handle without FILE_SHARE_DELETE can itself block replacement.
            while state.stat().st_size == previous_size:
                require(proc.poll() is None and time.monotonic() < deadline, "no pending writer")
                time.sleep(.02)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=15)
    finally:
        os.close(guard)
    require(json.loads(state.read_bytes())["status"] == "pending", "interruption missed")
    after = t.core("check", "--stats")
    require(after["cache"]["read"] == "interrupted" and not after["cache"]["reused"],
            "interrupted proof reused")


def windows_dispatch(parent):
    driver = Path(shutil.which("rustc.exe")).absolute()
    wrapper = parent / "core-rustc.exe"
    shutil.copy2(shutil.which("cargo-core"), wrapper)
    env = dict(os.environ, CORE_S_WRAPPER_DRIVER=str(driver), RUSTC=str(driver))
    for args, ok in [(["--print", "cfg", "--cfg", 'witness="a b 测试"'], True),
                     (["--not-a-core-flag"], False)]:
        direct = subprocess.run([driver, *args], env=env, capture_output=True, timeout=30)
        via = subprocess.run([wrapper, driver, *args], env=env, capture_output=True, timeout=30)
        require((direct.returncode == 0) == ok and direct.returncode == via.returncode
                and direct.stdout == via.stdout and direct.stderr == via.stderr, "wrapper parity")
    wrong = subprocess.run([wrapper, parent / "other.exe"], env=env, capture_output=True, timeout=30)
    require(wrong.returncode == 3 and not wrong.stdout, "foreign compiler")


def check(parent):
    parent = parent / "nested" / "workspace" / "deep"
    parent.mkdir(parents=True)
    t = Trial(parent, "starter")
    doc = t.core("check")
    snap = doc["snapshot"]
    root = parent / "target/core/v1"
    native = root / "native"
    folder = native / snap
    if os.name == "nt":
        windows_dispatch(parent)
        alias = native / snap.upper()
        alias.mkdir()
        t.core("check", rc=2)
        require(alias.is_dir(), "case alias adopted")
        alias.rmdir()
    folder.mkdir()
    exe = folder / ("core-rustc.exe" if os.name == "nt" else "env")
    exe.write_bytes(b"not our wrapper")
    bad = t.core("check", rc=2)
    require(bad["status"] == "UNKNOWN" and exe.read_bytes() == b"not our wrapper", "wrapper adoption")
    exe.unlink()
    if os.name != "nt":
        exe.symlink_to("/bin/false")
        t.core("check", rc=2)
        require(os.readlink(exe) == "/bin/false", "link changed")
        exe.unlink()
    folder.rmdir()
    t.core("check")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(t.core, "query", t.symbol, "--snapshot", snap) for _ in range(4)]
        for f in futures:
            result = f.result()
            require(result["snapshot"] == snap and result["status"] == "PASS", "concurrent reader")
        snapshots = [pool.submit(t.core, "check", "--rules", v, "--cold")
                     for v in ("v0.2", "v0.4", "v0.5", "v0.6", "v0.8")]
        ids = {f.result()["snapshot"] for f in snapshots}
        require(len(ids) == 5 and snap in ids, "cross-snapshot channels")
    state, = root.glob("*/state.json")
    if os.name == "nt":
        windows_busy(t, state)
    killed_writer(t, state, native)
    # Simulate recovery from a committed tombstone and a partial unpublished write.
    partial = state.parent / "stage-orphan.tmp"
    partial.write_bytes(b'{"payload":')
    state.write_text(json.dumps({"status": "pending"}))
    doc = t.core("check", "--stats")
    require(doc["cache"]["read"] == "interrupted" and not doc["cache"]["reused"], "old proof hit")
    require(partial.read_bytes() == b'{"payload":', "unexpected cleanup")
    outside = parent / "sentinel"
    outside.mkdir()
    renamed = state.parent.with_name("original")
    state.parent.rename(renamed)
    redirect(state.parent, outside)
    try:
        bad = t.core("query", t.symbol, rc=3)
        require("result" not in bad and not list(outside.iterdir()), "cache redirect")
    finally:
        unlink_redirect(state.parent)
        renamed.rename(state.parent)
    t.core("check")
    require(not list(native.iterdir()), "wrapper leak")
    print("G1 path, pre-existing wrapper, concurrent snapshots, killed writer, pending state and redirect checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="core G1 测试 ") as folder:
        check(Path(folder).resolve())
