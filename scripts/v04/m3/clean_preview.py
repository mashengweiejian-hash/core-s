"""An external OS watcher around a complete mixed check and bound L2 preview."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import time

from views import Lab, FLAGS, check, DEB
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watch import Watch, calibrate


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
    barrier = x.work / "barrier"
    barrier.mkdir()
    observer = x.work / ("observer.exe" if os.name == "nt" else "observer")
    subprocess.run(["rustc", "--edition", "2021", Path(__file__).resolve().parents[1] / "cargo_observer.rs",
                    "-o", observer], check=True)
    # Observer identity is part of the pool key, including during warmup.
    x.env.update(CARGO=str(observer), BASE_CARGO=str(Path(shutil.which("cargo")).absolute()), BARRIER=str(barrier))
    for marker in ("ack", "allow"):
        (barrier/marker).touch()
    warm = check(x, "--preview-stats")
    assert warm['cache']['advice']['adapter_builds'] == 1
    calibrate(x.work)
    cold = observe(x, regular, barrier, False)
    hot = observe(x, regular, barrier, True)
    assert cold == hot


def observe(x, regular, barrier, reuse):
    for marker in ('ack', 'arrived', 'done', 'allow'):
        (barrier/marker).unlink()
    extra = [] if reuse else ['--preview-cache', 'off']
    watch = Watch(x.app)
    proc = subprocess.Popen([x.cli, 'check', '--json', '--stats', '--preview-stats', *FLAGS, *extra],
                            env=x.env, cwd=x.app, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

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
            wait('done')
            for i, w in enumerate(witnesses):
                assert not w.changed(), ('regular', 'materials', 'pins')[i]
        finally:
            for w in witnesses:
                w.close()
            (barrier/'allow').touch()
        raw, _ = proc.communicate(timeout=240)
        assert not watch.changed()
    finally:
        watch.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    doc = json.loads(raw)
    assert proc.returncode == 1 and len(doc['preview_cache']) == 1
    assert doc['preview_cache'][0]['source'] == ('hit' if reuse else 'disabled')
    assert doc['cache']['advice']['adapter_builds'] == 1
    assert [op['behavior'] for d in doc['diagnostics'] for op in d.get('available_operations', [])] == ['BOUNDED_PASS']
    x.record('mixed-write-witness', reuse=reuse, app=0, regular=0, materials=0, pins=0, adapter_builds=1)
    return doc['diagnostics'], doc['roots'], doc['status']


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
