"""An external OS watcher around a complete mixed check and bound L2 preview."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import time

from views import Lab, FLAGS, DEB
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watch import Watch, calibrate


SOURCES = ('disabled', 'unsupported', 'unavailable', 'built', 'hit')
STAGES = set("""
    off key home pool obtain producer graph prepare check build pack
    finish script artifact filename walk depth member count payload size manifest
    rebind store deadline unpack ready built fallback
    missing malformed before_start before_arrived before_done before_output
""".split())


def save(x, phase, raw, rc, fallback='missing'):
    """Append a closed projection before any verdict, including on malformed output."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        value = {}
        if raw:
            fallback = 'malformed'
    def obj(v):
        return v if isinstance(v, dict) else {}
    def number(v):
        return v if type(v) is int and 0 <= v < 1 << 63 else None
    def category(v, choices, default):
        return v if isinstance(v, str) and v in choices else default

    doc = obj(value)
    rows = doc.get('preview_cache')
    count = len(rows) if isinstance(rows, list) else None
    row = obj(rows[0]) if count == 1 else {}
    source = category(row.get('source'), SOURCES, 'missing')
    stage = category(row.get('stage'), STAGES, fallback)
    counters = {k:number(row.get(k)) for k in ('fresh','image_bytes','prepare_us','copy_us')}
    builds = obj(obj(doc.get('cache')).get('advice')).get('adapter_builds')
    record = dict(case='mixed-preview', phase=category(phase, ('warm','off','on','fault'), 'other'),
                  source=source, stage=stage, rows=count, code=number(rc),
                  adapter_builds=number(builds), **counters)
    with (x.out/'events.jsonl').open('a', encoding='utf-8') as f:
        print(json.dumps(record, separators=(',',':')), file=f, flush=True)
        os.fsync(f.fileno())
    return doc


def run(x):
    regular = x.work / "regular"
    x.env["CARGO_TARGET_DIR"] = str(regular)
    x.env.pop("CARGO_PROFILE_DEV_DEBUG", None)
    x.install(x.grants())
    src = x.app / "src/ledger.rs"
    src.write_text(src.read_text().replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}') +
                   "\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn rival(amount:u32)->u32{amount}\n", newline="\n")
    ns = DEB.rsplit("::", 1)[0]
    x.manifest.write_text(x.original + f'\n[[workspace.metadata.core.replacements]]\nfrom="{ns}::due"\nto="{ns}::rival"\npropagate=false\n', newline="\n")
    barrier = attach(x)
    try:
        p = x.run(x.cli, 'check', '--preview-stats', '--json', *FLAGS, '--stats', check=False)
    except BaseException:
        save(x, 'warm', None, None, 'before_output')
        raise
    warm = save(x, 'warm', p.stdout, p.returncode)
    assert warm['effective_exit_code'] == p.returncode
    assert warm['cache']['advice']['adapter_builds'] == 1
    calibrate(x.work)
    cold = observe(x, regular, barrier, False)
    hot = observe(x, regular, barrier, True)
    assert cold == hot


def attach(x):
    barrier = x.work / "barrier"
    barrier.mkdir()
    observer = x.work / ("observer.exe" if os.name == "nt" else "observer")
    subprocess.run(["rustc", "--edition", "2021", Path(__file__).resolve().parents[1] / "cargo_observer.rs",
                    "-o", observer], check=True)
    # Observer identity is part of the pool key, including during warmup.
    x.env.update(CARGO=str(observer), BASE_CARGO=str(Path(shutil.which("cargo")).absolute()), BARRIER=str(barrier))
    for marker in ("ack", "allow"):
        (barrier/marker).touch()
    return barrier


def observe(x, regular, barrier, reuse, *, fault=False):
    for marker in ('ack', 'arrived', 'done', 'allow'):
        (barrier/marker).unlink()
    extra = [] if reuse else ['--preview-cache', 'off']
    watch = Watch(x.app)
    proc = subprocess.Popen([x.cli, 'check', '--json', '--stats', '--preview-stats', *FLAGS, *extra],
                            env=x.env, cwd=x.app, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    phase = 'fault' if fault else 'on' if reuse else 'off'
    waiting = 'before_arrived'
    recorded = False

    def wait(marker):
        start = time.monotonic()
        while not (barrier / marker).is_file():
            assert proc.poll() is None and time.monotonic()-start < 120, marker
            time.sleep(.005)

    try:
        wait('arrived')
        witnesses = [Watch(path) for path in (regular, x.home/'.core-s-material-v1', x.home/'.core-s-pins-v1')]
        try:
            (barrier/'ack').touch()
            waiting = 'before_done'
            wait('done')
            writes = [w.changed() for w in witnesses]
        finally:
            for w in witnesses:
                w.close()
            (barrier/'allow').touch()
        waiting = 'before_output'
        raw, _ = proc.communicate(timeout=240)
        app_write = watch.changed()
        doc = save(x, phase, raw, proc.returncode)
        recorded = True
        for i, changed in enumerate(writes):
            assert not changed, ('regular', 'materials', 'pins')[i]
        assert not app_write
    finally:
        watch.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if not recorded:
            save(x, phase, None, proc.returncode, waiting)
    assert proc.returncode == 1 and len(doc['preview_cache']) == 1
    assert doc['preview_cache'][0]['source'] == ('unavailable' if fault else 'hit' if reuse else 'disabled')
    if fault:
        assert doc['preview_cache'][0]['fresh'] == 0 and doc['preview_cache'][0]['stage'] == 'pool'
    assert doc['cache']['advice']['adapter_builds'] == 1
    assert [op['behavior'] for d in doc['diagnostics'] for op in d.get('available_operations', [])] == ['BOUNDED_PASS']
    x.record('mixed-write-witness', reuse=reuse, app=0, regular=0, materials=0, pins=0, adapter_builds=1)
    return doc['diagnostics'], doc['roots'], doc['status']


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
