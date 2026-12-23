"""Native directory change witnesses. Keep descriptors open until the probe exits."""
import ctypes
import os
import select
import sys


class Watch:
    def __init__(self, root):
        self.handles = []
        nodes = [root] + [p for p in root.rglob('*') if not p.is_symlink()]
        if os.name == 'nt':
            from ctypes import wintypes as w
            lib = self.lib = ctypes.WinDLL('kernel32', use_last_error=True)
            find = lib.FindFirstChangeNotificationW
            find.argtypes, find.restype = [w.LPCWSTR, w.BOOL, w.DWORD], w.HANDLE
            lib.FindCloseChangeNotification.argtypes = [w.HANDLE]
            lib.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
            token = find(str(root), True, 1 | 2 | 4 | 8 | 16 | 64 | 256)
            assert token not in (None, ctypes.c_void_p(-1).value)
            self.handles.append(token)
        elif sys.platform == 'darwin':
            self.queue = select.kqueue()
            flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE | select.KQ_NOTE_ATTRIB
            for node in nodes:
                fd = os.open(node, os.O_RDONLY)
                self.handles.append(fd)
                event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=flags)
                self.queue.control([event], 0, 0)
        else:
            lib = ctypes.CDLL(None, use_errno=True)
            fd = lib.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            assert fd >= 0
            self.handles.append(fd)
            for node in nodes:
                assert lib.inotify_add_watch(fd, os.fsencode(node), 0xfc0 | 0x0e) >= 0

    def changed(self):
        if os.name == 'nt':
            rc = self.lib.WaitForSingleObject(self.handles[0], 50)
            assert rc in (0, 258), rc
            return rc == 0
        if sys.platform == 'darwin':
            return bool(self.queue.control([], 1, .05))
        return bool(select.select(self.handles, [], [], .05)[0])

    def close(self):
        if hasattr(self, 'queue'):
            self.queue.close()
        for fd in self.handles:
            if os.name == 'nt':
                self.lib.FindCloseChangeNotification(fd)
            else:
                os.close(fd)


def calibrate(parent):
    test = parent/'canary'
    test.mkdir()
    w = Watch(test)
    (test/'gone').write_bytes(b'x')
    (test/'gone').unlink()
    assert w.changed()
    w.close()
    empty = Watch(test)
    assert not empty.changed()
    empty.close()
