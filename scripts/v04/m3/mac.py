"""One native Mac, one clean checkout and one serial M3.1 receipt."""
from pathlib import Path
import os
import platform
import shutil
import subprocess
import sys

from serial import dispatch

ROOT = Path(__file__).resolve().parents[3]


def jobs(work, binstall):
    prefix = work/'c/bin'
    cli = prefix/'cargo-core'
    old = work/'r/bin/cargo-core'
    base = work/'g'
    py = [sys.executable, '-Bu']
    yield 'lint', [*py,'scripts/ci.py','lint']
    yield 'install', ['cargo','install','--locked','--offline','--path','crates/cargo-core','--root',prefix.parent]
    yield 'm3', [*py,'scripts/v04/m3/suite.py',work/'m3',cli,binstall]
    yield 'invoice', [*py,'scripts/v04/mixed/accept.py',work/'i',cli]
    for name in ('sdk','rules','native','m2a','m2b','top_up','m2c','slices','m3'):
        yield 'check_'+name, [*py,'scripts/check_'+name+'.py']
    yield 'references', ['rustfmt','--edition','2021','--check','scripts/m2b/top_up.rs',
                         'scripts/m2c/net.rs','scripts/m2c/separator.rs','scripts/m3/observe.rs',
                         'scripts/v04/cargo_observer.rs']
    yield 'package', [*py,'scripts/package_check.py']
    yield 'demos', [*py,'scripts/ci.py','demos']
    for name in ('stats_protocol','arithmetic','redirect','validate'):
        args = [] if name == 'arithmetic' else [work/name,prefix]
        yield name, [*py,'scripts/v04/'+name+'.py',*args]
    yield 'g0', [*py,'scripts/v04/freeze.py',base]
    yield 'baseline', ['cargo','install','--locked','--offline','--root',old.parent.parent,
                       '--path',base/'source/crates/cargo-core']
    for tag, exe, ver in [('released',old,'v0.3'),('default',cli,'v0.3'),('new',cli,'v0.4')]:
        yield 'public_'+tag,[*py,'scripts/v04/public.py',work/tag,exe,ver]
    yield 'ledger', [*py,'scripts/v04/test_history.py']
    for tag, repo, exe in [('released',base/'source',old),('actual',ROOT,cli)]:
        rules = ['v0.1','v0.2','v0.3'] + (['v0.4'] if tag=='actual' else [])
        yield 'g2_'+tag, [*py,'scripts/v04/history.py',base,repo,exe,tag,*rules]
    yield 'clean', ['git','diff','--exit-code']


def run(work, binstall):
    assert __debug__ and (sys.platform,platform.machine()) == ('darwin','arm64')
    assert os.environ['CARGO_NET_OFFLINE']=='true'
    assert not subprocess.check_output(['git','status','--porcelain'],cwd=ROOT)
    assert not (ROOT/'target').exists()
    work.mkdir(mode=0o700)
    env = dict(os.environ, PATH=str(work/'c/bin')+os.pathsep+os.environ['PATH'])
    assert shutil.disk_usage(work).free > 4 * 1024**3
    dispatch(work/'log', jobs(work,binstall), ROOT, env,
             stopped=lambda: (work/'STOP').exists())


if __name__ == '__main__':
    run(*(Path(p).resolve() for p in sys.argv[1:]))
