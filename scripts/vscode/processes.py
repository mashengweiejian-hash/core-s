"""Read-only sampling of one isolated editor tree. No names, argv or environment in evidence."""
import ctypes as C
import errno
import json
import os
from pathlib import Path
import struct
import sys
from threading import Event, Thread
import time
from typing import NamedTuple


class Row(NamedTuple):
    birth: int
    parent: int
    session: int


def linux():
    # /proc/PID/stat fields 4, 6 and 22. The comm field may contain spaces or ')'.
    uid = os.getuid()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            fields = (entry / "stat").read_bytes().rsplit(b") ", 1)[1].split()
            yield int(entry.name), Row(int(fields[19]), int(fields[1]), int(fields[3]))
        except (FileNotFoundError, ProcessLookupError):
            continue


# Darwin LP64 sys/sysctl.h, sys/proc.h. A kinfo_proc is 648 bytes:
# start timeval 0, flags 32, state 36, pid 40, ruid 392, euid 420, ppid 560, pgid 564.
_P_LP64 = 0x00000004
_P_WEXIT = 0x00002000  # sys/proc.h: working on exiting
_KINFO = struct.Struct("=qi20xIb3xi348xI24xI136xii80x")
_SELF = struct.Struct("=12xIII4xI88xQQ")  # PROC_PIDTBSDINFO, observer only


class _Info(NamedTuple):
    sec: int
    usec: int
    flags: int
    state: int
    pid: int
    ruid: int
    euid: int
    parent: int
    group: int

    @property
    def birth(self):
        if self.sec <= 0 or not 0 <= self.usec < 1_000_000:
            raise RuntimeError("Missing child creation time")
        return self.sec * 1_000_000 + self.usec


def _observer():
    # The observer cannot exit or recycle its own PID during this call.
    # Cross-check the offsets and start time against a second native ABI.
    lib = C.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    buf = C.create_string_buffer(_SELF.size)
    C.set_errno(0)
    n = lib.proc_pidinfo(os.getpid(), 3, C.c_uint64(0), buf, len(buf))
    native_errno = C.get_errno()
    if n != _SELF.size:
        if native_errno:
            raise OSError(native_errno, os.strerror(native_errno))
        raise RuntimeError("Process table self-check failed")
    return _SELF.unpack(buf)


def _decode(data, observer):
    if not data or len(data) % _KINFO.size:
        raise RuntimeError("Incomplete process table")
    rows = {}
    for fields in _KINFO.iter_unpack(data):
        item = _Info(*fields)
        if item.pid == 0:
            continue
        if item.pid < 0 or item.pid in rows:
            raise RuntimeError("Inconsistent editor process identity")
        rows[item.pid] = item
    own = rows.get(os.getpid())
    if (not own or own.birth <= 0 or own.parent != os.getppid()
            or not own.flags & _P_LP64 or own.flags & _P_WEXIT or own.state == 5
            or own.ruid != os.getuid() or own.euid != os.geteuid() or own.group != os.getpgrp()
            or (own.pid, own.parent, own.euid, own.ruid, own.sec, own.usec) != observer):
        raise RuntimeError("Process table self-check failed")
    return rows


def _table(observer):
    if C.sizeof(C.c_void_p) != 8:
        raise RuntimeError("Requires native 64-bit Python")
    query = C.CDLL(None, use_errno=True).sysctl
    query.argtypes = [C.POINTER(C.c_int), C.c_uint, C.c_void_p, C.POINTER(C.c_size_t),
                      C.c_void_p, C.c_size_t]
    query.restype = C.c_int
    mib = (C.c_int * 3)(1, 14, 0)  # CTL_KERN, KERN_PROC, KERN_PROC_ALL
    size = 1024 * 1024
    while size <= 128 * 1024 * 1024:
        buf = C.create_string_buffer(size)
        length = C.c_size_t(size)
        if query(mib, len(mib), buf, C.byref(length), None, 0) == 0:
            if length.value > size:
                raise RuntimeError("Incomplete process table")
            return _decode(memoryview(buf)[:length.value], observer)
        native_errno = C.get_errno()
        if native_errno != errno.ENOMEM:
            raise OSError(native_errno, os.strerror(native_errno))
        # Discard the entire short buffer, never combine partial snapshots.
        size *= 2
    raise RuntimeError("Process table exceeds limit")


class _IdentityError(RuntimeError):
    """Only fixed classifications and numeric observations leave the sampler."""

    reasons = {"GONE_STILL_LISTED", "GONE_STILL_RESOLVES", "DENIED_GROUP_CHANGED",
               "SID_MISSING_LIVE", "LIVE_WITHOUT_BIRTH", "LIVE_BIRTH_CHANGED", "ROOT_OR_SESSION_CHANGED"}

    def __init__(self, reason, pid, before, after, tracked, number=None):
        super().__init__(reason if reason in self.reasons else "IDENTITY_UNKNOWN")
        self.errno = number
        row = after.get(pid) or before.get(pid)
        self.details = dict(pid=pid, state=row.state if row else None, tracked=pid in tracked,
                            in_before=pid in before, in_after=pid in after)


def darwin(tracker=None):
    observer = _observer()
    before = _table(observer)
    me = os.getpid()
    users = {os.getuid(), os.geteuid()}
    root = tracker.pid if tracker else None
    history = tracker.known if tracker else set()
    live = tracker.live if tracker else set()
    sessions = tracker.sessions if tracker else set()
    if root is not None and not history:
        sessions = {root}  # Protect the new session during the launch snapshot too.
    historical_ids = {pid for pid, _ in history}
    # A PID alone is not a lifetime. Keep history for detecting reuse in
    # Tracker._sample, but only require a stable birth for live identities.
    tracked = live | {me}
    if root is not None and root not in historical_ids:
        tracked.add(root)
    for pid in historical_ids & before.keys():
        if (pid, before[pid].birth) in history:
            tracked.add(pid)

    errors = {}
    lookups = {}
    same_group = set()
    for pid, item in before.items():
        if (users.isdisjoint((item.ruid, item.euid)) and pid not in tracked
                and pid not in historical_ids and item.parent not in tracked and item.group not in sessions):
            continue
        try:
            lookups[pid] = os.getsid(pid)
        except OSError as exc:
            errors[pid] = exc.errno
            if pid == me:
                raise
            if exc.errno in (errno.ESRCH, errno.ENOENT):
                lookups[pid] = None
            elif (exc.errno == errno.EPERM and pid not in tracked and item.parent not in tracked
                  and item.group == before[me].group and item.group > 0 and item.group not in sessions):
                # Members of the observer's own process group necessarily
                # share its session. Never infer membership from UID alone.
                same_group.add(pid)
                lookups[pid] = os.getsid(0)
            else:
                raise
    if lookups.get(me) != os.getsid(0):
        raise RuntimeError("Process table self-check failed")

    # getsid is a separate syscall. Bind it to the same birth on both sides.
    after = _table(observer)
    family = tracked - {me}
    family.update(pid for pid, sid in lookups.items() if sid in sessions)
    for rows in (before, after):
        while True:
            children = {pid for pid, row in rows.items()
                        if row.parent in family or row.group in sessions}
            if children <= family:
                break
            family.update(children)

    # A stable group with a known session can also disambiguate an
    # unrelated exit outside the observer's own process group.
    outside = set()
    for pid, sid in lookups.items():
        if sid is None or sid in sessions or pid in family or pid in same_group:
            continue
        first = before[pid]
        last = after.get(pid)
        if (last and first.group > 0 and first.group == last.group
                and (first.sec, first.usec) == (last.sec, last.usec)):
            outside.add(first.group)

    # exit1 can detach the session before removing a non-zombie from the
    # process table. Defer only this exact lifetime, never the observer.
    pending = {}

    def defer_exit(pid, birth, reason, number):
        if pid == me or after[pid].birth != birth:
            raise _IdentityError(reason, pid, before, after, tracked, number)
        if pid == root and any(row.parent != me or row.group != root
                               for row in (before.get(pid), after[pid]) if row):
            raise _IdentityError("ROOT_OR_SESSION_CHANGED", pid, before, after, tracked, number)
        pending[pid] = birth, reason, number

    def require_gone(pid, birth):
        # A dead leader can leave a live session. Its descendants are
        # checked independently. Never apply a recycled PID to its old owner.
        record = after.get(pid)
        if record and record.state == 5:  # SZOMB
            return
        try:
            sid = os.getsid(pid)
        except OSError as exc:
            if exc.errno not in (errno.ESRCH, errno.ENOENT):
                raise
            if not record:
                return
            defer_exit(pid, birth, "GONE_STILL_LISTED", exc.errno)
            return
        if record is None:
            record = _table(observer).get(pid)
        if record is not None:
            if record.state == 5:
                return
            if (record.birth != birth and sid not in sessions and record.group not in sessions
                    and record.parent not in tracked and record.parent not in family):
                return
        raise _IdentityError("GONE_STILL_RESOLVES", pid, before, after, tracked, errors.get(pid))

    terminal = None
    for pid in live - before.keys():
        if pid not in tracker.parents:
            raise _IdentityError("LIVE_WITHOUT_BIRTH", pid, before, after, tracked)
        require_gone(pid, tracker.parents[pid])
    for pid, sid in lookups.items():
        item = before[pid]
        other = after.get(pid)
        if pid in live and (pid, item.birth) not in history:
            raise _IdentityError("LIVE_BIRTH_CHANGED", pid, before, after, tracked, errors.get(pid))
        if other is None:
            if pid in tracked or pid in family or item.parent in tracked:
                require_gone(pid, item.birth)
            continue
        if (item.sec, item.usec) != (other.sec, other.usec):
            if pid in tracked or pid in family or item.parent in tracked or other.parent in tracked:
                require_gone(pid, item.birth)
            continue  # Never splice two different lifetimes.
        if pid in same_group and (other.group != item.group or other.parent in tracked):
            raise _IdentityError("DENIED_GROUP_CHANGED", pid, before, after, tracked, errors.get(pid))
        if other.state == 5 and pid != me:
            continue
        if sid is None:
            if (pid not in tracked and pid not in family
                    and item.parent not in tracked and other.parent not in tracked):
                # An unrelated exiting process may remain in KERN_PROC_ALL
                # after getsid stops resolving. Require independent evidence.
                if item.group == other.group and (item.group in outside or other.flags & _P_WEXIT):
                    continue
                # Darwin may keep an exiting task enumerable beyond both
                # snapshots. Share one bounded terminal check across all
                # such PIDs. Elapsed time alone never proves an exit.
                if terminal is None:
                    time.sleep(0.05)
                    terminal = _table(observer)
                current = terminal.get(pid)
                if current is None or current.state == 5:
                    continue
                if (current.birth == item.birth and current.group == other.group == item.group
                        and current.parent not in tracked and current.parent not in family
                        and current.flags & _P_WEXIT):
                    continue
                raise _IdentityError("SID_MISSING_LIVE", pid, before, after, tracked, errors[pid])
            defer_exit(pid, item.birth, "SID_MISSING_LIVE", errors[pid])
            continue
        if (sid < 0 or item.parent < 0 or (pid == root and pid in tracked
                and (item.parent != me or other.parent != me or sid != pid))):
            raise _IdentityError("ROOT_OR_SESSION_CHANGED", pid, before, after, tracked, errors.get(pid))
        yield pid, Row(item.birth, item.parent, sid)

    # One budget for the whole snapshot, even during a burst of exits.
    # Neither elapsed time nor P_WEXIT proves termination.
    deadline = time.monotonic() + 0.5
    for delay in (0.01, 0.02, 0.04, 0.06, 0.06, 0.06, 0.06, 0.06):
        if not pending or time.monotonic() + delay >= deadline:
            break
        time.sleep(delay)
        for pid, (birth, reason, number) in pending.items():
            try:
                os.getsid(pid)
            except OSError as exc:
                if exc.errno not in (errno.ESRCH, errno.ENOENT):
                    raise
            else:
                # The original identity is still unresolved. Do not splice
                # a recovered session into the earlier failed lookup.
                raise _IdentityError(reason, pid, before, after, tracked, number)
        current = _table(observer)
        if time.monotonic() > deadline:
            break
        leader = current.get(root)
        if root in tracked and root not in pending and leader and leader.state != 5:
            original = before.get(root)
            if (not original or leader.birth != original.birth
                    or leader.parent != me or leader.group != root):
                raise _IdentityError("ROOT_OR_SESSION_CHANGED", root, before, current, tracked)
        for pid, (birth, reason, number) in list(pending.items()):
            row = current.get(pid)
            if row is None:
                del pending[pid]
            elif row.birth != birth:
                # A different birth must be independently outside the tree.
                if (row.group not in outside or row.group in sessions
                        or row.parent in tracked or row.parent in family):
                    raise _IdentityError(reason, pid, before, current, tracked, number)
                del pending[pid]
            elif pid == root and (row.parent != me or row.group != root):
                raise _IdentityError("ROOT_OR_SESSION_CHANGED", pid, before, current, tracked, number)
            elif row.state == 5:  # SZOMB
                del pending[pid]
    if pending:
        pid, (_, reason, number) = next(iter(pending.items()))
        raise _IdentityError(reason, pid, before, after, tracked, number)


def windows():
    # Native x64 SYSTEM_PROCESS_INFORMATION. Read numeric creation time and
    # inherited PID across nested Jobs, including after the parent exits.
    if C.sizeof(C.c_void_p) != 8:
        raise RuntimeError("Requires native 64-bit Python")
    query = C.WinDLL("ntdll").NtQuerySystemInformation
    query.argtypes = [C.c_ulong, C.c_void_p, C.c_ulong, C.POINTER(C.c_ulong)]
    query.restype = C.c_ulong
    length = C.c_ulong()
    size = 1024 * 1024
    while size <= 128 * 1024 * 1024:
        buf = C.create_string_buffer(size)
        status = query(5, buf, size, C.byref(length))
        if status == 0:
            break
        if status != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
            raise RuntimeError("Cannot enumerate editor processes")
        size = max(size * 2, length.value)
    else:
        raise RuntimeError("Process table exceeds limit")
    # NextEntryOffset, CreateTime (100 ns), UniqueProcessId, InheritedFromUniqueProcessId.
    header = struct.Struct("<I28xQ40xQQ")
    offset = 0
    while offset + header.size <= length.value:
        delta, birth, pid, ppid = header.unpack_from(buf, offset)
        if pid > 0:
            yield pid, Row(birth, ppid, 0)
        if delta == 0:
            return
        if delta < header.size:
            break
        offset += delta
    raise RuntimeError("Incomplete process table")


def snapshot(tracker=None):
    get = {"linux": linux, "darwin": darwin, "win32": windows}[sys.platform]
    rows = dict(get(tracker) if sys.platform == "darwin" else get())
    # Check the ABI on the observer, including parent and creation fields.
    own = rows.get(os.getpid())
    if not own or own.birth <= 0 or own.parent != os.getppid():
        raise RuntimeError("Process table self-check failed")
    return rows


def monitor_error(exc):
    # Only static observer messages or OS error text. str(exc) can contain paths or argv.
    number = getattr(exc, "errno", None)
    if type(number) is not int:
        number = None
    message = "<redacted>"
    if isinstance(exc, OSError) and number in errno.errorcode:
        message = os.strerror(number)
    elif isinstance(exc, RuntimeError) and str(exc) in {
        "Cannot enumerate editor processes", "Cannot identify editor process",
        "Inconsistent editor process identity", "Requires native 64-bit Python",
        "Process table exceeds limit", "Incomplete process table",
        "Process table self-check failed", "Missing child creation time",
    }:
        message = str(exc)

    fields = dict(pid=None, n=None, birth=None, state=None, tracked=None, in_before=None, in_after=None)
    frames = []
    tb = exc.__traceback__
    while tb:
        frame = tb.tb_frame
        if frame.f_globals is globals():
            name = frame.f_code.co_name
            frames.append(dict(function=name, line=tb.tb_lineno))
            local = frame.f_locals
            for key in ("pid", "n", "birth", "actual", "ppid", "length", "status", "native_errno"):
                if type(local.get(key)) is int:
                    fields[key] = local[key]
            if name == "_sample" and "row" in local:
                fields["birth"] = local["row"].birth
            if name == "snapshot" and local.get("own") is not None:
                fields.update(pid=os.getpid(), birth=local["own"].birth)
        tb = tb.tb_next
    if isinstance(exc, _IdentityError):
        message = str(exc)
        fields.update(exc.details)
    if number is None and fields.get("native_errno"):
        number = fields["native_errno"]
    return dict(type=type(exc).__name__, message=message, errno=number, frames=frames,
                function=frames[-1]["function"] if frames else None, **fields)


class Tracker:
    """Start immediately after Popen (start_new_session=True on Unix).
    Call verify once, after leaving the context and waiting for editor exit.
    """

    def __init__(self, pid):
        self.pid = pid
        self.stop = Event()
        self.thread = Thread(target=self._monitor, name="editor-exit-observer", daemon=False)
        self.failed = False
        self.known = set()
        self.reused = set()
        self.parents = {}
        self.sessions = set()
        self.live = set()
        self.samples = 0
        self.peak = 0
        self.adopted = set()

    def __enter__(self):
        rows = snapshot(self)
        root = rows.get(self.pid)
        if not root or root.birth <= 0 or root.parent != os.getpid():
            raise RuntimeError("Editor not directly observed at launch")
        if os.name != "nt" and root.session != self.pid:
            raise RuntimeError("Editor needs an isolated session")
        self.known.add((self.pid, root.birth))
        if os.name != "nt":
            self.sessions.add(self.pid)
        self._sample(rows)
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop.set()
        self.thread.join()
        # An existing timeout or driver error must remain the primary failure.
        if self.failed and exc_type is None:
            raise RuntimeError("Lost editor process coverage")

    def _monitor(self):
        try:
            while not self.stop.wait(0.075):
                self._sample(snapshot(self))
        except Exception as exc:
            self.failed = True
            # The first fault ends sampling. Flush it even if the host is still waiting.
            detail = monitor_error(exc)
            detail.update(editor_pid=self.pid, samples=self.samples)
            print("G4 monitor failure", json.dumps(detail, sort_keys=True), flush=True)

    def _sample(self, rows):
        self.samples += 1
        # Keep old identities after exit. A newly created task with the same
        # PID must not inherit ownership of the original task's descendants.
        alive = {(pid, row.birth) for pid, row in rows.items()}
        live = alive & self.known
        by_pid = self.parents
        self.reused.update((pid, birth) for pid, birth in alive
                           if pid in by_pid and (pid, birth) not in self.known)
        if os.name != "nt":
            # A private session outlives its leader. This catches double forks
            # reparented to init or launchd even if their parent was short lived.
            for sid in list(self.sessions):
                if sid in rows and (sid, rows[sid].birth) not in self.known:
                    self.sessions.discard(sid)
        while True:
            count = len(live)
            for pid, row in rows.items():
                key = pid, row.birth
                if key in live:
                    continue
                parent = rows.get(row.parent)
                child = parent and (row.parent, parent.birth) in live and row.birth >= parent.birth
                if os.name == "nt" and not child:
                    # Inherited PIDs do not change on exit. Use only an earlier
                    # generation, never a new process that recycled that PID.
                    child = (row.parent in by_pid and row.birth >= by_pid[row.parent]
                             and (not parent or parent.birth > row.birth))
                if not child and row.session not in self.sessions:
                    continue
                if row.birth <= 0:
                    raise RuntimeError("Missing child creation time")
                live.add(key)
                if not child:
                    self.adopted.add(key)
                if os.name != "nt" and row.session == pid:
                    self.sessions.add(pid)
            if len(live) == count:
                break
        # A reused PID stops identifying its previous family even if the
        # unrelated replacement has also exited by the following sample.
        for pid, birth in alive:
            if pid in by_pid and by_pid[pid] != birth:
                del by_pid[pid]
        self.parents.update(live)
        self.known.update(live)
        if sys.platform == "darwin":
            self.live = {pid for pid, _ in live}
        self.peak = max(self.peak, len(live))
        return live

    def verify(self, pids):
        if not self.stop.is_set() or self.thread.is_alive() or self.failed:
            raise RuntimeError("Incomplete editor observation")
        ids = set(pids)
        if any(type(pid) is not int or pid <= 1 or pid == self.pid for pid in ids):
            raise RuntimeError("Invalid reported CLI identity")
        deadline = time.monotonic() + 12
        clean = 0
        while time.monotonic() < deadline:
            try:
                live = self._sample(snapshot(self))
            except _IdentityError as exc:
                self.failed = True
                print("G4 verify failure", json.dumps(monitor_error(exc), sort_keys=True), flush=True)
                raise
            if sys.platform == "darwin" and time.monotonic() >= deadline:
                break
            clean = 0 if live else clean + 1
            if clean >= 3:
                if not ids.issubset({pid for pid, _ in self.known}):
                    raise RuntimeError("Reported CLI was not observed in the isolated tree")
                return {"samples": self.samples, "observed": len(self.known), "peak": self.peak,
                        "reported_cli": len(ids), "reused": len(self.reused),
                        "adopted": len(self.adopted), "clear_samples": clean, "remaining": 0}
            time.sleep(0.15)
        raise RuntimeError("Editor tree did not exit cleanly")
