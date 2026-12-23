"""Cancellation for one child launched with start_new_session=True."""
import os
import signal
import subprocess
import time


def snapshot(leader):
    # A new session created by Popen has SID == PGID == original child PID.
    # Its group can outlive the leader. Ignore zombies, never signal an
    # unrelated reused PID, a foreign session or a different user.
    assert leader > 1 and leader != os.getpgrp()
    # macOS ps may be setuid. Never count the observer as a child of a
    # dispatcher while its own nested cleanup is taking a snapshot.
    table = subprocess.check_output(
        ["ps", "-axo", "pid=,pgid=,uid=,stat="], text=True, timeout=3, start_new_session=True)
    live = []
    for row in table.splitlines():
        pid, group, uid, status = row.split(None, 3)
        if int(group) != leader or status.startswith("Z"):
            continue
        pid = int(pid)
        try:
            if os.getsid(pid) != leader:
                raise PermissionError("different session")
            if os.getpgid(pid) != leader:
                raise PermissionError("different group")
            if int(uid) != os.getuid():
                raise PermissionError("unowned process group")
        except ProcessLookupError:
            continue
        live.append(pid)
    return live


def members(leader, record=None):
    # ps and getsid/getpgid are separate observations. A process can exit
    # or enter its own session in between. Discard the entire questionable
    # snapshot. Never signal from it or equate a lookup failure with zero.
    try:
        return snapshot(leader)
    except PermissionError as exc:
        if record:
            record("inspection-error", errno=exc.errno, line=exc.__traceback__.tb_next.tb_lineno)
        return snapshot(leader)


def stop(proc, record):
    leader = proc.pid

    def remaining():
        proc.poll()
        return members(leader, record)

    def terminate(sig):
        active = remaining()
        if not active:
            return
        # Do not target an entire group after reaping its leader. Validate
        # membership again at signal time, including for orphaned helpers.
        for pid in active:
            try:
                if os.getsid(pid) != leader or os.getpgid(pid) != leader:
                    continue
                os.kill(pid, sig)
            except ProcessLookupError:
                continue
            except PermissionError as exc:
                record("signal-error", signal=sig.name, errno=exc.errno)
        record("signal", signal=sig.name, members=len(active))

    def drained():
        until = time.monotonic() + 3
        while remaining():
            if time.monotonic() >= until:
                return False
            time.sleep(.025)
        return True

    terminate(signal.SIGTERM)
    if not drained():
        terminate(signal.SIGKILL)
        if not drained():
            raise RuntimeError("active members after cleanup")
    proc.wait(timeout=3)
    if remaining():
        raise RuntimeError("residual process group")
    record("verified", active=0, child_exit=proc.returncode)
