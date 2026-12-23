"""Export only numeric/public fixture results and digests. No process environment or raw build logs."""
from common import *
from contextlib import contextmanager


@contextmanager
def writing():
    # Single-use slot, never acquired again. A collector that got here first
    # excludes a late post step, even after the index is published.
    (TMP/'post.slot').touch(exist_ok=False)
    try:
        yield
    finally:
        (TMP/'post.closed').touch(exist_ok=False)


def wait_for_close(seconds=25):
    (TMP/'collect.slot').touch(exist_ok=False)
    try:
        (TMP/'post.slot').touch(exist_ok=False)
    except FileExistsError:
        deadline = time.monotonic() + seconds
        while not (TMP/'post.closed').is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError('writer still active; no final index')
            time.sleep(.05)
    if (TMP/'.core-m3-active').exists():
        raise RuntimeError('batch lease still active')
    for log in [OUT/'watch-cleanup.jsonl', *(TMP/d/'cleanup.jsonl' for d in
                ('pledged', 'preflight', 'joining', 'exam', 'watch'))]:
        if log.exists() and any(json.loads(line)['step'] == 'error' for line in log.read_bytes().splitlines()):
            raise RuntimeError('cleanup incomplete; no final index')


def scan(root):
    result = {}
    for path in root.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('unexpected redirect')
        if path.is_file():
            result[path.relative_to(root).as_posix()] = digest(path)
    return result


def seal():
    # Copy after all logs have closed. Verify both sides before atomically
    # publishing a detached directory. Late diagnostics cannot change it.
    frozen = TMP/'sealed-evidence'
    stage = TMP/'collecting'
    original = scan(OUT)
    if not original or 'digest-index.json' in original or frozen.exists():
        raise ValueError('empty or reused evidence')
    shutil.copytree(OUT, stage, symlinks=True)
    if scan(stage) != original or scan(OUT) != original:
        raise RuntimeError('evidence changed during collection')
    save(stage/'digest-index.json', original)
    stage.rename(frozen)
def run():
    if JOB=='keeper':return
    wait_for_close()
    for mask in ['dist/receipt.json','dist/sharing.jsonl','dist/negative.json','dist/bundle/SHA256SUMS','bench/report/*.json*',
                 'g/actual/*.jsonl','g/released/*.jsonl','*/records/events.jsonl','preview_binding/*/records/events.jsonl',
                 'validate/report/events.jsonl','redirect/events.jsonl','stats_protocol/events.jsonl','default/**/decisions.jsonl','new/**/decisions.jsonl']:
        for p in LAB.glob(mask):
            if not p.is_file() or p.is_symlink():continue
            buf=p.read_bytes()
            rel=p.relative_to(LAB)
            if b'Authorization: ' in buf or b'://x-access-token:' in buf:raise ValueError('credential')
            if p.name=='decisions.jsonl':
                buf=b''.join(encode(dict(id=v['id'],passed=v['passed'],raw=sha(encode(v))))+b'\n'
                             for v in map(json.loads,buf.splitlines()))
            dest=OUT/'regression'/rel
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(buf.replace(str(TMP).encode(),b'$TEMP').replace(str(ROOT).encode(),b'$PRODUCT'))
    seal()
if __name__=='__main__':run()
