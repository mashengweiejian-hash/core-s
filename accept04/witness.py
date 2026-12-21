"""Retain the native verdict; only collect supplemental local evidence on a hit."""
import hashlib
import json
import os
from pathlib import Path
import select
import sys
import time

from watch import Watch as NativeWatch


def describe(fd):
    s = os.fstat(fd)
    return dict(inode=s.st_ino, mode=s.st_mode, size=s.st_size,
                modified=s.st_mtime_ns, changed=s.st_ctime_ns, accessed=s.st_atime_ns)


class Watch(NativeWatch):
    def __init__(self, root):
        super().__init__(root)
        self.trace = None
        if sys.platform != 'darwin':
            return
        # Do not read, consume or reset any event on the native queue.
        import fcntl
        self.trace = select.kqueue()
        self.ids = {}
        self.start_ns = time.time_ns()
        try:
            flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE | select.KQ_NOTE_ATTRIB
            for fd in self.handles:
                raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b'\0', 1)[0]
                rel = Path(os.fsdecode(raw)).relative_to(Path(root).resolve()).as_posix()
                self.ids[fd] = (hashlib.sha256(rel.encode()).hexdigest(), describe(fd))
                event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=flags)
                self.trace.control([event], 0, 0)
        except BaseException:
            self.close()
            raise

    def changed(self):
        result = super().changed()
        if result and self.trace is not None:
            record = dict(armed_ns=self.start_ns, detected_ns=time.time_ns(), events=[])
            try:
                for event in self.trace.control([], len(self.handles), 0):
                    key, before = self.ids[event.ident]
                    record['events'].append(dict(path_sha256=key, bits=event.fflags,
                                                 before=before, after=describe(event.ident)))
                path = Path(os.environ['RUNNER_TEMP'])/'evidence'/'native-events.jsonl'
                with path.open('a', encoding='utf-8') as out:
                    print(json.dumps(record, sort_keys=True), file=out, flush=True)
                    os.fsync(out.fileno())
            except Exception as error:
                print('WITNESS_ERROR', type(error).__name__, file=sys.stderr)
        return result

    def close(self):
        if self.trace is not None:
            self.trace.close()
            self.trace = None
        super().close()
