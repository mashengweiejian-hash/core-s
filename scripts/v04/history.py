"""Replay the public Unix histories and compare every result, including supplementary records."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys
from transfer import sha


def run(work, source, binary, name, versions):
    sys.path.insert(0, str(work/'public/scripts/m4'))
    import compare
    out = work/name
    out.mkdir()
    expected = json.loads((work/'public/scripts/m4/history.json').read_bytes())
    ident = sha(binary)

    def single(version):
        with (out/(version+'.log')).open('xb') as log:
            subprocess.run([sys.executable, '-Bu', 'scripts/regress.py', '--rules', version,
                            '--binary', binary, '--save', out/version], cwd=source,
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        a, b = compare.load(out, version, ident)
        ref = 'v0.3' if version == 'v0.4' else version
        old = {k: h for h, k in expected['rows' if sys.platform == 'darwin' else 'portable'][ref]}
        assert set(old) == set(a) | set(b)
        changes = []
        with (out/(version+'.jsonl')).open('x') as file:
            for key, record in (a | b).items():
                if version == 'v0.4':
                    record = json.loads(json.dumps(record).replace('"v0.4"', '"v0.3"'))
                digest = compare.tag(record if sys.platform == 'darwin' else compare.portable(record))
                if digest != old[key]:
                    changes.append(key)
                print(json.dumps(dict(case=key, auxiliary=key in b, expected=old[key], actual=digest)), file=file)
        print(version, len(a), len(b), 'deltas', len(changes), changes[:8], flush=True)
        assert not changes and ident == sha(binary)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(single, versions))


if __name__ == '__main__':
    run(*(Path(p).resolve() for p in sys.argv[1:4]), sys.argv[4], sys.argv[5:])
