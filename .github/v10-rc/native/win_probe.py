"""Independent native access checks. The test oracle never calls the installer."""
import contextlib
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

DELETE = 0x10000
SHARING_VIOLATION = 32
READ_ATTRIBUTES = 0x80
LIST_DIRECTORY = READ_DATA = 1
WRITE_DATA = 2
api = ctypes.WinDLL("kernel32", use_last_error=True)
create = api.CreateFileW
create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
create.restype = w.HANDLE
close = api.CloseHandle
close.argtypes = [w.HANDLE]
close.restype = w.BOOL


@contextlib.contextmanager
def native(path, access, share):
    h = create(str(path), access, share, None, 3, 0x02000000, None)
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not close(h):
            raise ctypes.WinError(ctypes.get_last_error())


def request(path, access=DELETE):
    try:
        with native(path, access, 7):
            return 0
    except OSError as exc:
        return exc.winerror


def released(path, name, log, access=DELETE):
    # A signalled process can still own a mapped section. Observe the kernel,
    # without retrying an installation, changing its timeout or accepting 32.
    start = time.monotonic()
    while True:
        code = request(path, access)
        log(name, f"released-{int(1000*(time.monotonic()-start))}ms", code)
        if code == 0:
            return
        assert code == SHARING_VIOLATION and time.monotonic() - start < 3
        time.sleep(.025)


def independent(log):
    with tempfile.TemporaryDirectory(prefix="core-share-") as tmp:
        folder = Path(tmp)/"probe"
        folder.mkdir()
        binary = folder/"probe.exe"
        shutil.copyfile(Path(os.environ["SystemRoot"])/"System32/cmd.exe", binary)
        for name, path, mode in (("directory", folder, LIST_DIRECTORY), ("executable", binary, READ_DATA)):
            for label, access in (("attributes", READ_ATTRIBUTES), ("read", mode)):
                with native(path, access, 3):
                    status = request(path)
                    log(name, label, status)
                    if label == "read":
                        assert status == SHARING_VIOLATION
                status = request(path)
                log(name, label+"-released", status)
                assert status == 0
        with subprocess.Popen([binary, "/D", "/Q", "/C", "echo READY& set /p answer="],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=folder) as proc:
            try:
                assert proc.stdout.readline().strip() == b'READY' and proc.poll() is None
                log("image", "mapped-delete", request(binary))
                log("image", "mapped-write", request(binary, WRITE_DATA))
                with native(binary, READ_DATA, 3):
                    status = request(binary)
                    log("image", "mapped-and-held", status)
                    assert status == SHARING_VIOLATION and proc.poll() is None
            finally:
                proc.communicate(b"done\r\n", timeout=5)
        del proc
        released(binary, "image", log)
        # The test owns only this disposable copy. A successful DELETE open
        # can precede teardown of the last section object on process exit.
        start = time.monotonic()
        while True:
            try:
                binary.unlink()
                log("image", "fixture-unlinked", 0)
                break
            except OSError as exc:
                log("image", "fixture-release-pending", exc.winerror)
                if exc.winerror not in (5, 32) or time.monotonic()-start >= 3:
                    raise
                time.sleep(.025)


if __name__ == "__main__":
    independent(lambda obj, step, code: print(json.dumps(dict(object=obj, step=step, winerror=code)), flush=True))
