"""G1 development probes. Run with a real installed cargo-core in disposable projects."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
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


def check(parent):
    t = Trial(parent, "starter")
    doc = t.core("check")
    snap = doc["snapshot"]
    root = parent / "target/core/v1"
    native = root / "native"
    folder = native / snap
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
    state, = root.glob("*/state.json")
    if os.name == "nt":
        windows_busy(t, state)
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
    print("G1 path, pre-existing wrapper, concurrent readers, pending state and redirect checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="core G1 测试 ") as folder:
        check(Path(folder).resolve())
