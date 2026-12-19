"""Export immutable public inputs. No working copy or historical fixture edits."""
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
from transfer import sha

ROOT = Path(__file__).resolve().parents[2]
BASE = '867d4cb140593c4f7122aabd991883feb4cae2ae'
TREE = '25e35edca7af6f22b539dd544de48934804758de'
OLD = '95da66d190ceff19b4d81a43076e5b021f0a027a'
TAGS = {'v0.2.0': 'f201e44717d8535b40b7aba565e2432f8dfdaf77',
        'v0.2.1': '941e059584ac9c020d79b86e1a16ab3055f281dc',
        'v0.3.0': '21b0eef619f828ca2d6c3c611e2df77b41999c4e'}


def read(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def export(ref, dest, *files):
    data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive',
                                    '--format=tar', ref, *files], cwd=ROOT)
    dest.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(data)) as tree:
        assert all(e.isfile() or e.isdir() for e in tree)
        tree.extractall(dest, filter='data')
    return {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file()}


def host(path):
    if os.name == 'nt':
        cpu = read('powershell.exe', '-NoProfile', '-Command', '(Get-CimInstance Win32_Processor)[0].Name')
        fs = read('powershell.exe', '-NoProfile', '-Command',
                  f"(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='{path.drive}'\").FileSystem")
    elif sys.platform == 'darwin':
        cpu = read('sysctl', '-n', 'machdep.cpu.brand_string')
        fs = read('stat', '-f', '%T', path)
        fs = 'apfs' if ' (apfs,' in read('mount').lower() and path.as_posix().startswith('/private/tmp/') else fs
    else:
        cpu = next(x.split(':', 1)[1].strip() for x in Path('/proc/cpuinfo').read_text().splitlines()
                   if x.startswith('model name'))
        fs = read('stat', '-f', '-c', '%T', path)
    compiler = read('rustc', '-vV')
    triple = {'darwin': 'aarch64-apple-darwin', 'linux': 'x86_64-unknown-linux-gnu',
              'win32': 'x86_64-pc-windows-msvc'}[sys.platform]
    assert 'host: ' + triple in compiler
    return dict(system=platform.platform(), cpu=cpu, fs=fs, target=triple, rustc=compiler,
                cargo=read('cargo', '-Vv'), python=platform.python_version(),
                jobs=os.environ['CARGO_BUILD_JOBS'], offline=os.environ['CARGO_NET_OFFLINE'],
                image=os.getenv('ImageVersion', 'local'), profile='release CLI, dev fixture')


def freeze(work):
    assert __debug__ and os.environ['CARGO_NET_OFFLINE'] == 'true'
    work.mkdir(mode=0o700)
    assert read('git', 'rev-parse', BASE + '^{tree}') == TREE
    for name, obj in TAGS.items():
        assert read('git', 'rev-parse', 'refs/tags/' + name) == obj
    assert read('git', 'rev-parse', 'v0.3.0^{commit}') == BASE
    files = export(BASE, work / 'source')
    history = export(OLD, work / 'public', 'scripts/m4')
    profiles = json.loads((work / 'public/scripts/m4/history.json').read_bytes())
    assert [len(profiles['rows'][v]) for v in ('v0.1', 'v0.2', 'v0.3')] == [448, 520, 520]
    assert len([k for k in files if k.endswith('Cargo.lock')]) >= 5
    here = Path(__file__).parent
    harness = {p.name: sha(p) for p in sorted(here.iterdir()) if p.suffix in ('.rs', '.py')}
    summary = dict(commit=BASE, tree=TREE, tags=TAGS, files=files, replay=OLD,
                   history=history, tools=harness, host=host(work))
    out = work / 'baseline.json'
    out.write_text(json.dumps(summary, ensure_ascii=True, sort_keys=True, indent=2)+'\n', encoding='utf-8')
    print('G0', sha(out), len(files), len(history), summary['host'], flush=True)


if __name__ == '__main__':
    freeze(Path(sys.argv[1]).resolve())
