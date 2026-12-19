"""Real nested serial cancellation with an unrelated sentinel session."""
from pathlib import Path
import errno
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from serial import dispatch

HERE = Path(__file__).resolve()
PY = sys.executable


def read(path):
    return list(map(json.loads, path.read_text().splitlines()))


def nested(root):
    child = """
from pathlib import Path
import os, subprocess, sys, time
p = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])
Path('active').write_text(str(os.getpid()))
p.wait()
"""
    dispatch(root/'inside', [('tree', [PY, '-c', child])], root)


def test():
    from owned_group import members
    # A stale snapshot cannot authorize a signal or hide a live process.
    evidence = []
    def note(kind, **event):
        evidence.append(kind)
    with patch('owned_group.snapshot', side_effect=[PermissionError(errno.EPERM, 'lookup'), [777]]):
        assert members(999, note) == [777] and evidence == ['inspection-error']
    with patch('owned_group.snapshot', side_effect=PermissionError(errno.EPERM, 'foreign')):
        try:
            members(999, note)
        except PermissionError:
            pass
        else:
            raise AssertionError('unconfirmed ownership')

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        # Leases are per dispatch directory parent.
        (d/'inner').mkdir()
        other = subprocess.Popen([PY,'-c','import time;time.sleep(60)'], start_new_session=True)
        try:
            started = time.monotonic()

            def stop_now():
                assert time.monotonic()-started < 10
                return (d/'inner/active').exists()

            try:
                dispatch(d/'outer', [('nested',[PY,'-B',HERE,d/'inner']),
                                     ('forbidden',[PY,'-c','raise SystemExit(5)'])], d, stopped=stop_now)
            except InterruptedError:
                pass
            else:
                raise AssertionError('missing stop')
            assert read(d/'outer/phases.jsonl')[-1]['error']=='InterruptedError'
            inside = read(d/'inner/inside/phases.jsonl')[-1]
            if 'error' not in inside or not (d/'inner/inside/cleanup.jsonl').exists():
                print('state', inside, read(d/'outer/cleanup.jsonl'))
                print('inner', (d/'outer/nested.log').read_text()[-750:])
            assert inside['error']=='SystemExit' and inside['exit']==143
            for folder in (d/'outer', d/'inner/inside'):
                trail = read(folder/'cleanup.jsonl')
                print(folder.name, trail, flush=True)
                end = trail[-1]
                assert end['step']=='verified' and end['active']==0, (folder.name, read(folder/'cleanup.jsonl'))
            assert not members(int((d/'inner/active').read_text()))
            assert not (d/'outer/forbidden.log').exists()

            original = os.kill
            failed = []
            def inject(pid, sig):
                assert pid != other.pid
                if sig == signal.SIGTERM:
                    failed.append(pid)
                    raise PermissionError(errno.EPERM, "test")
                original(pid, sig)

            ready = d/'ready'
            cmd = [PY, '-c', "from pathlib import Path;import time;Path('ready').touch();time.sleep(20)"]
            with patch('owned_group.os.kill', side_effect=inject):
                try:
                    dispatch(d/'permission',[('denied',cmd)],d,stopped=ready.exists)
                except InterruptedError:
                    pass
                else:
                    raise AssertionError('lost first failure')
            assert len(failed)==1 and not members(failed[0])
            assert read(d/'permission/phases.jsonl')[-1]['error']=='InterruptedError'
            audit = read(d/'permission/cleanup.jsonl')
            assert audit[0]['errno']==errno.EPERM and audit[-1]['active']==0
            assert other.poll() is None
            print(json.dumps(dict(nested=inside['exit'], injected=audit[0]['errno'],
                                  active=0, other_alive=True, dispatched_after_stop=0)))
        finally:
            if other.poll() is None:
                other.terminate()
            other.wait(timeout=3)


if __name__ == '__main__' and os.name != 'nt':
    if len(sys.argv)==2:
        nested(Path(sys.argv[1]))
    else:
        test()
