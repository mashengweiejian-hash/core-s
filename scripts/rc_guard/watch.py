"""Independent watchdog for a simultaneous stage on trusted local/remote adapters."""
import ctypes as C
from dataclasses import dataclass
import json
import os
import queue
import re
import secrets
import signal
import subprocess
import threading
import time

from control import require, stop, seal_hold

if os.name != "nt":
    from v04.m3 import owned_group


@dataclass(frozen=True)
class Stage:
    host: str
    name: str
    command: tuple
    deadline: float
    silence: float


class Job:
    """Native Windows x64 Job. Child cannot start work until admission succeeds."""
    def __init__(self):
        require(C.sizeof(C.c_void_p) == 8, "x64 required")
        dll = C.WinDLL("kernel32", use_last_error=True)
        handle = C.c_void_p
        self.handle = None
        self.close_handle = dll.CloseHandle
        self.close_handle.argtypes = [handle]
        dll.CreateJobObjectW.restype = handle
        dll.CreateJobObjectW.argtypes = [handle, C.c_wchar_p]
        self.assign = dll.AssignProcessToJobObject
        self.assign.argtypes = [handle, handle]
        self.kill = dll.TerminateJobObject
        self.kill.argtypes = [handle, C.c_uint]
        self.query = dll.QueryInformationJobObject
        self.query.argtypes = [handle, C.c_int, handle, C.c_uint, handle]
        dll.SetInformationJobObject.argtypes = [handle, C.c_int, handle, C.c_uint]
        self.handle = dll.CreateJobObjectW(None, None)
        require(self.handle, "job creation refused")
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION.BasicLimitInformation.LimitFlags
        limits = (C.c_uint * 36)()
        limits[4] = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not dll.SetInformationJobObject(self.handle, 9, limits, C.sizeof(limits)):
            self.close_handle(self.handle)
            raise OSError("job limit refused")

    def active(self):
        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses
        result = (C.c_uint * 12)()
        require(self.query(self.handle, 1, result, C.sizeof(result), None), "job query failed")
        return result[10]


class Peer:
    def __init__(self, stage):
        self.stage = stage
        self.messages = queue.Queue(maxsize=128)
        self.heartbeats = 0
        self.exit_receipt = False
        self.closed = False
        self.clean = False
        self.started = self.last = time.monotonic()
        self.job = Job() if os.name == "nt" else None
        try:
            self.proc = subprocess.Popen(stage.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, start_new_session=not self.job)
            if self.job and not self.job.assign(self.job.handle, int(self.proc._handle)):
                # No GO was sent. This specific child is still behind the barrier.
                self.proc.kill()
                self.proc.wait(timeout=5)
                raise OSError("job assignment refused")
        except BaseException:
            if self.job:
                self.job.close_handle(self.job.handle)
            raise
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            while True:
                line = self.proc.stdout.readline(200)
                self.messages.put_nowait((time.monotonic(), line))
                if not line:
                    return
        except (OSError, ValueError, queue.Full):
            self.bad_stream = True

    def send(self, data):
        # A child can close the read end before poll() reports its exit.
        # Write control frames directly so a failed STOP leaves no bytes
        # for a buffered close to send again during mandatory job cleanup.
        while data:
            count = os.write(self.proc.stdin.fileno(), data)
            if not count:
                raise BrokenPipeError
            data = data[count:]

    def arm(self, identity):
        self.key = (identity + " " + secrets.token_hex(16)).encode()
        self.send(b"GO " + self.key + b"\n")

    def poll(self):
        if getattr(self, "bad_stream", False):
            return "stream"
        now = time.monotonic()
        if now - self.started >= self.stage.deadline:
            return "timeout"
        for _ in range(128):
            try:
                at, msg = self.messages.get_nowait()
            except queue.Empty:
                break
            if not msg:
                self.closed = True
                self.eof_at = at
            elif self.exit_receipt or not msg.endswith(self.key + b"\n"):
                return "protocol"
            elif msg == b"BEAT " + self.key + b"\n":
                self.last = at
                self.heartbeats += 1
            elif msg == b"EXIT 0 " + self.key + b"\n" and self.heartbeats:
                self.exit_receipt = True
            else:
                return "protocol"
        code = self.proc.poll()
        if code:
            return "killed" if code < 0 or code == 137 else "nonzero"
        if self.closed:
            if code == 0:
                return "done" if self.exit_receipt else "missing-receipt"
            if now - self.eof_at > 0.25:
                return "stream"
        if now - self.last >= self.stage.silence:
            return "heartbeat"
        return None

    def cancel(self):
        if self.proc.poll() is None:
            try:
                self.send(b"STOP\n")
            except (BrokenPipeError, OSError):
                pass

    def drain(self, failed):
        try:
            if self.job:
                residual = self.job.active()
                if residual:
                    require(self.job.kill(self.job.handle, 143), "job termination refused")
                until = time.monotonic() + 4
                while self.job.active() and time.monotonic() < until:
                    time.sleep(.02)
                self.proc.wait(timeout=3)
                require(not self.job.active(), "residual job")
            else:
                residual = owned_group.members(self.proc.pid)
                owned_group.stop(self.proc, lambda *args, **kwargs: None)
            self.reader.join(timeout=2)
            require(not self.reader.is_alive(), "control pipe open")
            self.proc.stdout.close()
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            self.clean = True
            require(failed or not residual, "unexpected descendants")
        finally:
            if self.job:
                self.job.close_handle(self.job.handle)

    def report(self):
        return dict(host=self.stage.host, phase=self.stage.name, exit=self.proc.returncode,
                    deadline=self.stage.deadline, silence=self.stage.silence,
                    heartbeats=self.heartbeats, receipt=self.exit_receipt, drained=self.clean)


# Never substitute a raw child message, exception, argv or path into these fields.
REASONS = {
    "timeout": "Stage exceeded its own monotonic deadline.",
    "heartbeat": "No fresh peer heartbeat before the liveness deadline.",
    "stream": "Peer control stream closed or overflowed before process completion.",
    "nonzero": "Adapter returned a nonzero exit code.",
    "killed": "Adapter was terminated without a successful exit.",
    "missing-receipt": "Zero exit without a valid completion receipt.",
    "protocol": "Unexpected, repeated or unbound control record.",
    "cleanup": "Tree drain or residual verification failed.",
    "internal": "The watchdog could not start or inspect an adapter.",
    "external": "An external first-stop record was observed.",
    **{sig: "The watchdog received " + sig + "." for sig in ("INT", "TERM", "HUP")},
}


def watch(root, identity, stages, *, on_ready=None):
    """Run one frozen cohort once. Each adapter waits for GO before spawning children."""
    require(re.fullmatch("[a-f0-9]{64}", identity), "input identity")
    require(stages and len({s.host for s in stages}) == len(stages), "duplicate host")
    for s in stages:
        require(s.host in ("linux", "windows", "mac") and re.fullmatch("[a-z0-9-]{1,48}", s.name)
                and 0 < s.deadline <= 86400 and 0 < s.silence <= 86400, "invalid stage")
    if os.path.lexists(root):
        raise FileExistsError("batch already started")
    root.mkdir(mode=0o700)
    with (root / "START").open("x") as out:
        print(identity, file=out)
    peers = []
    previous = {}
    first = []
    errors = []

    def halt(phase, why):
        if not first:
            first.append((phase, why))
            stop(root, phase, why)

    def interrupt(name):
        halt("watchdog", name)

    try:
        for name in ("INT", "TERM", "HUP"):
            sig = getattr(signal, "SIG" + name, None)
            if sig is not None:
                previous[sig] = signal.signal(sig, lambda *_args, key=name: interrupt(key))
        for stage in stages:
            if first:
                break
            peers.append(Peer(stage))
        for peer in peers:
            if not first:
                peer.arm(identity)
        complete = set()
        notified = False
        while not first and len(complete) < len(peers):
            if (root / "STOP").exists():
                halt("watchdog", "external")
                break
            for peer in peers:
                if peer in complete:
                    continue
                outcome = peer.poll()
                if outcome == "done":
                    complete.add(peer)
                elif outcome:
                    halt(peer.stage.host + "-" + peer.stage.name, outcome)
                    break
            if on_ready and not notified and all(p.heartbeats for p in peers):
                notified = True
                on_ready(interrupt)
            if not first:
                time.sleep(.02)
    except Exception:
        halt("watchdog", "internal")
    finally:
        if first:
            # Deliver cancellation to both sides before waiting on either side.
            for peer in peers:
                peer.cancel()
            until = time.monotonic() + 2
            while any(p.proc.poll() is None for p in peers) and time.monotonic() < until:
                time.sleep(.02)
        for peer in peers:
            try:
                peer.drain(bool(first))
            except Exception:
                halt("watchdog", "cleanup")
                errors.append(peer.stage.host)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if (root / "STOP").exists() and not first:
        halt("watchdog", "external")
    summary = dict(identity=identity, peers=[p.report() for p in peers], cleanup_errors=errors)
    if first:
        phase, why = first[0]
        summary.update(verdict="HOLD", phase=phase, reason=why, diagnostic=REASONS[why])
    else:
        summary.update(verdict="complete")
    with (root / "result.json").open("x") as out:
        json.dump(summary, out, sort_keys=True, indent=2)
    if first:
        seal_hold(root)
    return summary
