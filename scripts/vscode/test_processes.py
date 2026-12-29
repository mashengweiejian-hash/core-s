"""Offline, synthetic process trees. Run with python3 -IB scripts/vscode/test_processes.py."""
import contextlib
import errno
import itertools
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import processes as monitor


def wait_for(predicate, seconds=10):
    end = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= end:
            raise RuntimeError("Synthetic process deadline")
        time.sleep(0.02)


def start(mode, directory, isolated=False):
    return subprocess.Popen([sys.executable, "-IB", str(SCRIPT), mode, str(directory)],
                            stdin=subprocess.DEVNULL, start_new_session=isolated and os.name == "posix")


def worker(mode, folder):
    def signal(name):
        return folder / name

    def hold():
        signal("writing").write_text(str(os.getpid()))
        signal("writing").rename(signal("ready"))
        wait_for(signal("stop").exists, 45)
        signal("released").touch()

    if mode == "leaf":
        hold()
    elif mode == "nested":
        child = start("leaf", folder)
        if child.wait(timeout=48):
            raise RuntimeError("Leaf failed")
    elif mode == "tree":
        mid = start("nested", folder)
        if mid.wait(timeout=50):
            raise RuntimeError("Parent failed")
    elif mode == "orphan":
        # Only this single-threaded helper forks. Observe the grandchild
        # for the first time after its intermediate parent has disappeared.
        mid = os.fork()
        if not mid:
            parent = os.getpid()
            if os.fork():
                os._exit(0)
            wait_for(lambda: os.getppid() != parent)
            hold()
            os._exit(0)
        if os.waitpid(mid, 0)[1]:
            raise RuntimeError("Intermediate parent failed")
        wait_for(signal("leave").exists, 45)
    elif mode == "churn":
        signal("ready").touch()
        wait_for(signal("go").exists)
        for _ in range(48):
            subprocess.run([sys.executable, "-ISB", "-c", "pass"], check=True)
        signal("done").touch()
        wait_for(signal("leave").exists)
    else:
        raise ValueError("Unknown worker")


@contextlib.contextmanager
def tree(mode):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        proc = start(mode, folder, True)
        try:
            wait_for((folder / "ready").exists)
            yield proc, folder
        finally:
            for marker in ("leave", "go", "stop"):
                (folder / marker).touch()
            proc.wait(timeout=12)
            if mode == "orphan" and (folder / "ready").exists():
                # Keep stop visible until the adopted worker acknowledges it.
                # The session leader may have exited before the test failed.
                leaf = int((folder / "ready").read_text())
                wait_for((folder / "released").exists)

                def reaped():
                    if sys.platform == "linux":
                        return os.waitpid(leaf, os.WNOHANG)[0] == leaf
                    try:
                        os.kill(leaf, 0)  # existence check only, never signal a reused PID
                    except ProcessLookupError:
                        return True
                    return False

                wait_for(reaped)


class ProcessTests(unittest.TestCase):
    def test_nested_tree(self):
        with tree("tree") as (proc, folder):
            leaf = int((folder / "ready").read_text())
            with monitor.Tracker(proc.pid) as tr:
                self.assertIn(leaf, tr.parents)
                self.assertGreaterEqual(len(tr.known), 3)
                (folder / "stop").touch()
                self.assertEqual(proc.wait(timeout=10), 0)
            result = tr.verify([leaf])
            self.assertEqual((result["clear_samples"], result["remaining"]), (3, 0))

    def test_short_lived_processes(self):
        with tree("churn") as (proc, folder):
            with monitor.Tracker(proc.pid) as tr:
                (folder / "go").touch()
                wait_for((folder / "done").exists, 30)
                wait_for(lambda: tr.samples >= 3)
                (folder / "leave").touch()
                self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(tr.verify([])["remaining"], 0)

    @unittest.skipUnless(hasattr(os, "fork"), "double fork requires POSIX")
    def test_adopted_survivor_blocks_verification(self):
        # A real live child must outlast the production verify deadline.
        if sys.platform == "linux":
            # Reap our own orphan even inside a container without an init.
            import ctypes
            prctl = ctypes.CDLL(None).prctl
            old = ctypes.c_int()
            self.assertEqual(prctl(37, ctypes.byref(old), 0, 0, 0), 0)  # PR_GET_CHILD_SUBREAPER
            self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
            self.addCleanup(prctl, 36, old.value, 0, 0, 0)
        with tree("orphan") as (proc, folder):
            leaf = int((folder / "ready").read_text())
            with monitor.Tracker(proc.pid) as tr:
                self.assertTrue(any(pid == leaf for pid, _ in tr.adopted))
                (folder / "leave").touch()
                self.assertEqual(proc.wait(timeout=10), 0)
            with self.assertRaisesRegex(RuntimeError, "did not exit cleanly"):
                tr.verify([leaf])
            self.assertEqual(monitor.snapshot(tr)[leaf].session, proc.pid)
        self.assertNotIn(leaf, monitor.snapshot(tr))
        self.assertFalse(tr._sample(monitor.snapshot(tr)))


@unittest.skipUnless(os.name == "posix", "POSIX identity fixtures")
class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.me = os.getpid()
        self.sid = os.getsid(0)
        self.group = os.getpgrp()
        self.root = max(self.me, self.sid, self.group) + 101
        self.other = self.root + 1
        self.tr = monitor.Tracker(self.root)
        self.tr.sessions.add(self.root)
        self.own = monitor._Info(100, 3, 4, 2, self.me, os.getuid(), os.geteuid(), os.getppid(), self.group)
        self.editor = self.own._replace(pid=self.root, parent=self.me, group=self.root, sec=200)
        self.unrelated = self.own._replace(pid=self.other, parent=1, sec=150)
        self.tr.known.add((self.root, self.editor.birth))
        self.tr.live.add(self.root)
        self.tr.parents[self.root] = self.editor.birth
        self.table = {x.pid: x for x in (self.own, self.editor, self.unrelated)}

    def sample(self, lookup, after=None, terminal=None, extra=()):
        def sid(pid):
            value = lookup.get(pid, self.root if pid == self.root else self.sid)
            if callable(value):
                value = value()
            if isinstance(value, OSError):
                raise value
            return value

        end = self.table if after is None else after
        tables = itertools.chain((self.table, end), extra, itertools.repeat(end if terminal is None else terminal, 20))
        with patch.object(monitor, "_observer", return_value=()), \
                patch.object(monitor, "_table", side_effect=tables), \
                patch.object(os, "getsid", side_effect=sid):
            return dict(monitor.darwin(self.tr))

    def test_native_offsets_and_corruption(self):
        data = bytearray(648)
        x = self.own
        for offset, fmt, value in [(0, "q", x.sec), (8, "i", x.usec), (32, "I", x.flags), (36, "b", x.state),
                                   (40, "i", x.pid), (392, "I", x.ruid), (420, "I", x.euid),
                                   (560, "i", x.parent), (564, "i", x.group)]:
            struct.pack_into("=" + fmt, data, offset, value)
        ref = (x.pid, x.parent, x.euid, x.ruid, x.sec, x.usec)
        self.assertEqual(monitor._decode(data, ref), {self.me: x})
        for offset in (0, 8, 40, 392, 420, 560, 564):
            corrupt = data.copy()
            corrupt[offset] ^= 1
            with self.assertRaises(RuntimeError):
                monitor._decode(corrupt, ref)
        for flags in (0, 4 | 0x2000):
            corrupt = data.copy()
            struct.pack_into("=I", corrupt, 32, flags)
            with self.assertRaises(RuntimeError):
                monitor._decode(corrupt, ref)
        for bad in (data[:-1], data + data, b""):
            with self.assertRaises(RuntimeError):
                monitor._decode(bad, ref)

    def test_unrelated_permission_and_pid_reuse(self):
        denied = PermissionError(errno.EPERM, "denied")
        rows = self.sample({self.other: denied})
        self.assertEqual(rows[self.other].session, self.sid)
        self.assertNotIn(self.other, dict(self.tr._sample(rows)))
        changed = dict(self.table)
        changed[self.other] = self.unrelated._replace(sec=300)
        self.assertNotIn(self.other, self.sample({}, changed))
        gone = ProcessLookupError(errno.ESRCH, "finishing")
        self.assertNotIn(self.other, self.sample({self.other: gone}))
        peer = self.other + 1
        self.table[peer] = self.unrelated._replace(pid=peer, group=peer)
        self.table[self.other] = self.unrelated._replace(group=peer)
        self.assertNotIn(self.other, self.sample({self.other: gone}))
        del self.table[peer]
        # No known peer: only a positive exit observation resolves ESRCH.
        exiting = dict(self.table)
        exiting[self.other] = self.table[self.other]._replace(flags=4 | 0x2000)
        self.assertNotIn(self.other, self.sample({self.other: gone}, exiting))
        ended = dict(self.table)
        del ended[self.other]
        self.assertNotIn(self.other, self.sample({self.other: gone}, terminal=ended))
        ended[self.other] = self.table[self.other]._replace(state=5)
        self.assertNotIn(self.other, self.sample({self.other: gone}, terminal=ended))
        with self.assertRaisesRegex(monitor._IdentityError, "SID_MISSING_LIVE"):
            self.sample({self.other: gone})
        self.table[self.other] = self.unrelated
        # The same PID is reused after the original tree member disappeared.
        # It must reach Tracker for reuse accounting, never as a descendant.
        self.tr.known.add((self.other, self.unrelated.birth - 1))
        self.tr.parents[self.other] = self.unrelated.birth - 1
        self.assertNotIn(self.other, dict(self.tr._sample(self.sample({}))))
        self.assertIn((self.other, self.unrelated.birth), self.tr.reused)
        self.assertNotIn(self.other, self.tr.parents)
        del changed[self.other]
        for err in (errno.ESRCH, errno.ENOENT):
            self.assertNotIn(self.other, self.sample({self.other: OSError(err, "gone")}, changed))

    def test_ambiguous_or_tracked_identity_stops(self):
        denied = PermissionError(errno.EPERM, "denied")
        for pid in (self.me, self.root):
            with self.assertRaises(PermissionError):
                self.sample({pid: denied})
        with self.assertRaises(RuntimeError):
            self.sample({self.root: self.sid})
        missing = ProcessLookupError(errno.ESRCH, "still present")
        with self.assertRaises(monitor._IdentityError) as failure:
            self.sample({self.root: missing})
        detail = monitor.monitor_error(failure.exception)
        self.assertEqual(detail["message"], "SID_MISSING_LIVE")
        self.assertEqual([detail[k] for k in ("pid", "state", "tracked", "in_before", "in_after", "errno")],
                         [self.root, 2, True, True, True, errno.ESRCH])
        self.assertNotIn("still present", str(detail))
        changed = dict(self.table)
        changed[self.root] = self.editor._replace(sec=300)
        with self.assertRaises(RuntimeError):
            self.sample({}, changed)
        changed = dict(self.table)
        changed[self.other] = self.unrelated._replace(group=self.root)
        with self.assertRaisesRegex(monitor._IdentityError, "DENIED_GROUP_CHANGED") as denied_group:
            self.sample({self.other: denied}, changed)
        info = monitor.monitor_error(denied_group.exception)
        self.assertEqual(info["errno"], errno.EPERM)
        self.assertFalse(info["tracked"])
        self.table[self.other] = changed[self.other]
        with self.assertRaisesRegex(monitor._IdentityError, "SID_MISSING_LIVE"):
            self.sample({self.other: missing})
        exiting = dict(self.table)
        for pid in (self.root, self.other):
            exiting[pid] = self.table[pid]._replace(flags=4 | 0x2000)
            with self.assertRaisesRegex(monitor._IdentityError, "SID_MISSING_LIVE"):
                self.sample({pid: missing}, exiting)
        with self.assertRaises(PermissionError):
            self.sample({self.other: denied})
        self.tr.known.add((self.other, self.unrelated.birth))
        self.tr.live.add(self.other)
        self.tr.parents[self.other] = self.unrelated.birth
        self.table[self.other] = self.unrelated._replace(ruid=os.getuid()+1, euid=os.geteuid()+1)
        with self.assertRaises(PermissionError):
            self.sample({self.other: denied})
        self.table[self.other] = self.unrelated._replace(sec=300)
        with self.assertRaises(RuntimeError):
            self.sample({})

    def test_missing_live_root_needs_exit_evidence(self):
        del self.table[self.root]
        with self.assertRaisesRegex(monitor._IdentityError, "GONE_STILL_RESOLVES"):
            self.sample({})
        gone = ProcessLookupError(errno.ESRCH, "gone")
        self.assertNotIn(self.root, self.sample({self.root: gone}))
        after = dict(self.table)
        after[self.root] = self.editor
        with self.assertRaisesRegex(monitor._IdentityError, "GONE_STILL_RESOLVES") as still_live:
            self.sample({}, after)
        info = monitor.monitor_error(still_live.exception)
        self.assertTrue(info["tracked"] and not info["in_before"] and info["in_after"])
        with self.assertRaisesRegex(monitor._IdentityError, "GONE_STILL_LISTED"):
            self.sample({self.root: gone}, after)
        after[self.root] = self.editor._replace(state=5)
        self.assertNotIn(self.root, self.sample({}, after))
        replacement = self.unrelated._replace(pid=self.root, sec=350)
        after[self.root] = replacement
        self.assertNotIn(self.root, self.sample({self.root: self.sid}, after))
        self.tr.live.clear()
        self.table[self.root] = replacement
        self.assertFalse(self.tr._sample(self.sample({self.root: self.sid})))
        self.assertIn((self.root, replacement.birth), self.tr.reused)
        self.assertNotIn(self.root, self.tr.sessions)

    def test_tracked_and_family_exit_window(self):
        child = self.editor._replace(pid=self.other, parent=self.root, sec=250)
        self.table[self.other] = child
        end = dict(self.table)
        gone = {self.me: self.own, self.root: self.editor}
        zombie = {**end, self.other: child._replace(state=5)}
        for kind in ("family", "tracked", "absent_before"):
            if kind == "tracked":
                self.tr.known.add((child.pid, child.birth))
                self.tr.live.add(child.pid)
                self.tr.parents[child.pid] = child.birth
            if kind == "absent_before":
                del self.table[child.pid]
            for number in (errno.ESRCH, errno.ENOENT):
                for final in (gone, zombie):
                    with self.subTest(kind=kind, error=number, absent=child.pid not in final):
                        rows = self.sample({child.pid: OSError(number, "exit")}, end, extra=[end, final])
                        self.assertNotIn(child.pid, rows)
                        self.assertEqual(rows[self.root].birth, self.editor.birth)

    def test_tracked_exit_deadline_and_sid_recovery(self):
        child = self.editor._replace(pid=self.other, parent=self.root, sec=250, flags=4 | 0x2000)
        self.table[child.pid] = child
        self.tr.known.add((child.pid, child.birth))
        self.tr.live.add(child.pid)
        self.tr.parents[child.pid] = child.birth
        end = dict(self.table)
        missing = ProcessLookupError(errno.ESRCH, "exit")
        for reason in ("SID_MISSING_LIVE", "GONE_STILL_LISTED"):
            if reason == "GONE_STILL_LISTED":
                del self.table[child.pid]
            with self.subTest(reason=reason), patch.object(time, "sleep") as pause:
                with self.assertRaisesRegex(monitor._IdentityError, reason):
                    self.sample({child.pid: missing}, end)
                self.assertGreater(pause.call_count, 0)
                self.assertLessEqual(sum(args[0] for args, _ in pause.call_args_list), 0.5)
                replies = iter([missing, self.root])
                with self.assertRaisesRegex(monitor._IdentityError, reason):
                    self.sample({child.pid: lambda: next(replies)}, end, extra=[end, {}])

    def test_exit_window_identity_checks(self):
        missing = ProcessLookupError(errno.ESRCH, "exit")
        self.table[self.other] = self.editor._replace(pid=self.other, parent=self.root, sec=250)
        gone = {self.me: self.own, self.root: self.editor}
        with self.assertRaisesRegex(RuntimeError, "self-check"):
            self.sample({self.other: missing}, extra=[RuntimeError("Process table self-check failed")])
        for changed in (self.editor._replace(parent=1), self.editor._replace(group=self.group)):
            with self.assertRaisesRegex(monitor._IdentityError, "ROOT_OR_SESSION_CHANGED"):
                self.sample({self.root: missing}, extra=[{**self.table, self.root: changed}, {self.me: self.own}])
        with self.assertRaisesRegex(monitor._IdentityError, "SID_MISSING_LIVE"):
            self.sample({self.other: missing}, extra=[{**gone, self.other: self.table[self.other]._replace(sec=400)}])
        with self.assertRaisesRegex(monitor._IdentityError, "ROOT_OR_SESSION_CHANGED"):
            self.sample({self.other: missing}, extra=[{**gone, self.root: self.editor._replace(parent=1)}])
        with patch.object(time, "monotonic", side_effect=[0, 0, 0.51]), patch.object(time, "sleep"):
            with self.assertRaisesRegex(monitor._IdentityError, "SID_MISSING_LIVE"):
                self.sample({self.other: missing}, extra=[gone])
        replacement = {**gone, self.other: self.unrelated._replace(sec=400)}
        self.assertNotIn(self.other, self.sample({self.other: missing}, extra=[replacement]))

    def test_exit_window_shared_by_siblings(self):
        ids = range(self.other, self.other + 12)
        gone = {self.me: self.own, self.root: self.editor}
        for pid in ids:
            self.table[pid] = self.editor._replace(pid=pid, parent=self.root, sec=250)
        with patch.object(time, "sleep") as pause:
            rows = self.sample({pid: OSError(errno.ESRCH, "exit") for pid in ids}, extra=[self.table, gone])
            self.assertEqual(set(rows), set(gone))
            self.assertEqual(pause.call_count, 2)

    def test_monitor_failure_is_terminal(self):
        with patch.object(monitor, "snapshot", side_effect=PermissionError(errno.EPERM, "denied")), \
                patch.object(self.tr.stop, "wait", return_value=False), patch("builtins.print"):
            self.tr._monitor()
        self.assertTrue(self.tr.failed)
        self.tr.stop.set()
        with self.assertRaisesRegex(RuntimeError, "Incomplete editor observation"):
            self.tr.verify([])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in {"tree", "nested", "leaf", "orphan", "churn"}:
        worker(sys.argv[1], Path(sys.argv[2]))
    else:
        unittest.main(verbosity=2)
