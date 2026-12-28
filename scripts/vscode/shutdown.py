"""Observe one isolated desktop. A clean exit is never inferred from window close."""
import ctypes as C
import json
import os
import re
import subprocess
import sys
import time

from processes import snapshot


def request_quit(proc, identity, binary):
    # The parent has not reaped this Popen, so the OS cannot reuse its PID.
    # Check birth, parent, private session and exact app image independently.
    if proc.poll() is not None:
        return "already-exited"
    pid = proc.pid
    row = snapshot().get(pid)
    if not row or row != identity or row.parent != os.getpid() or row.session != pid:
        return "identity-unavailable"
    image = C.create_string_buffer(4096)
    system = C.CDLL("/usr/lib/libproc.dylib")
    if system.proc_pidpath(pid, image, len(image)) <= 0 or os.fsdecode(image.value) != str(binary):
        return "image-unavailable"

    # AppKit sends a normal quit request that the app can decline. Never use
    # forceTerminate, a process name, or a bundle-wide application lookup.
    appkit = C.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    objc = C.CDLL("/usr/lib/libobjc.A.dylib")
    ptr = C.c_void_p
    objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [C.c_char_p]
    objc.objc_getClass.restype = objc.sel_registerName.restype = ptr

    def send(receiver, name, result=ptr, *args):
        fn = C.CFUNCTYPE(result, ptr, ptr, *(C.c_int for _ in args))(("objc_msgSend", objc))
        return fn(receiver, objc.sel_registerName(name), *args)

    pool = send(objc.objc_getClass(b"NSAutoreleasePool"), b"new")
    try:
        app = send(objc.objc_getClass(b"NSRunningApplication"),
                   b"runningApplicationWithProcessIdentifier:", ptr, pid)
        if not app or send(app, b"processIdentifier", C.c_int) != pid:
            return "application-unavailable"
        url = send(app, b"executableURL")
        file = send(url, b"fileSystemRepresentation", C.c_char_p)
        if file != os.fsencode(binary) or proc.poll() is not None:
            return "application-changed"
        return "requested" if send(app, b"terminate", C.c_bool) else "declined"
    finally:
        send(pool, b"drain", None)
        del appkit


def lifecycle(log, data, started):
    # Retain fixed event names and counts only. Include on-disk trace since
    # Electron's console can stop before the main process finishes.
    milestones = {
        "extension_exit": "exited with code: 0, signal:",
        "quit": "Lifecycle#quit() - begin",
        "before_quit": "Lifecycle#app.on(before-quit)",
        "windows_closed": "Lifecycle#app.on(window-all-closed)",
        "will_quit": "Lifecycle#app.on(will-quit) - begin",
        "shutdown": "Lifecycle#onWillShutdown.fire()",
        "quit_ready": "Lifecycle#app.on(will-quit) - calling app.quit()",
    }
    files = [log] + list((data / "logs").glob("*/main.log"))
    trace = []
    result = set()
    for item in files:
        if item.is_file() and not item.is_symlink() and item.stat().st_mtime_ns >= started:
            text = item.read_text(encoding="utf8", errors="replace")
            result.update(key for key, token in milestones.items() if token in text)
            joins = re.findall(r"Lifecycle#onWillShutdown - (begin|end) '([^']+)'", text)
            if len(joins) > len(trace):
                trace = joins
    return dict(events=sorted(result), begin=sum(a == "begin" for a, _ in trace),
                end=sum(a == "end" for a, _ in trace))


def wait(proc, tracker, binary, ctl, phase, data, bundle, limit, started):
    deadline = time.monotonic() + limit
    final = "reload" if phase == "edit" else phase
    receipt = ctl / (final + ".json")
    report = dict(phase=phase, deadline=limit, appkit="unused", timeout=False)
    issued = None
    origin = snapshot().get(proc.pid) if sys.platform == "darwin" else None
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if now >= deadline:
                raise subprocess.TimeoutExpired("isolated editor", limit)
            if phase == "edit":
                for ticket in ctl.glob("observe-*"):
                    pid = ticket.name.removeprefix("observe-")
                    if pid.isdecimal() and int(pid) in tracker.parents:
                        ticket.with_suffix(".seen").touch(exist_ok=True)
                        ticket.unlink()
            if origin and report["appkit"] == "unused" and receipt.is_file():
                if issued is None:
                    try:
                        value = json.loads(receipt.read_bytes())
                    except (ValueError, OSError):
                        value = {}
                    if value.get("phase") == final and value.get("ok") is True:
                        issued = now
                elif now - issued >= 6:
                    report["appkit"] = request_quit(proc, origin, binary)
            try:
                proc.wait(timeout=min(0.2, max(0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                continue
        return proc.returncode
    except subprocess.TimeoutExpired:
        report["timeout"] = True
        rows = snapshot()
        report["live_at_timeout"] = sum((pid, row.birth) in tracker.known for pid, row in rows.items())
        # Cleanup after a failed test only. Such a run always fails.
        proc.terminate()
        proc.wait(timeout=15)
        raise RuntimeError("EDITOR_TIMEOUT") from None
    finally:
        report.update(exit=proc.returncode, samples=tracker.samples, observed=len(tracker.known))
        report.update(lifecycle(ctl / (phase + ".log"), data, started))
        with (bundle / ("exit-" + phase + ".json")).open("x") as out:
            json.dump(report, out, indent=2)
        print("G4 lifecycle", json.dumps(report, sort_keys=True), flush=True)
