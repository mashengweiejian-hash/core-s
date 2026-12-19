"""Replay the public Unix histories. Compute new expectations before running v0.4."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys

from history_expect import differences, expected_rows, prepare, projection, write_diff
from history_identity import check_links, read, tag
from history_replay import check_replay
from transfer import sha


def run(work, source, binary, name, versions):
    assert __debug__
    sys.path.insert(0, str(work/'public/scripts/m4'))
    import compare
    out = work/name
    out.mkdir()
    frozen = read(work/'public/scripts/m4/history.json')
    scheme = 'rows' if sys.platform == 'darwin' else 'portable'
    old = {v: {k: h for h, k in rows} for v, rows in frozen[scheme].items()}
    ident = sha(binary)
    if 'v0.4' in versions:
        assert name != 'released'
        template, new, ids = prepare(work, out, compare, old['v0.3'])

    def single(version):
        expected = new if version == 'v0.4' else old[version]
        with (out/(version+'.log')).open('xb') as log:
            subprocess.run([sys.executable, '-Bu', 'scripts/regress.py', '--rules', version,
                            '--binary', binary, '--save', out/version], cwd=source,
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        a, b = compare.load(out, version, ident)
        actual = a | b
        for key in expected.keys() - actual.keys():
            write_diff(out, version, key, [('$', 'missing')])
        for key in actual.keys() - expected.keys():
            write_diff(out, version, tag(key), [('$', 'extra')])
        assert expected.keys() == actual.keys()
        changes = []
        reference = template if version == 'v0.4' else None
        with (out/(version+'.jsonl')).open('x') as file:
            for key, record in actual.items():
                item = projection(compare, record)
                digest = compare.tag(item)
                if digest != expected[key]:
                    changes.append(key)
                    if reference is None and name != 'released':
                        reference = expected_rows(work, compare, expected, version)
                    diff = (differences(reference[key], item) if reference is not None
                            else [('$', 'frozen_digest_mismatch')])
                    write_diff(out, version, key, diff)
                print(json.dumps(dict(case=key, auxiliary=key in b, expected=expected[key],
                                      actual=digest)), file=file)
        print(version, len(a), len(b), 'deltas', len(changes), changes[:8], flush=True)
        assert not changes and ident == sha(binary)
        if version == 'v0.4':
            links = check_links(out/version, ids)
            with (out/'links.jsonl').open('x') as sink:
                for symbol, edge in links.items():
                    print(json.dumps(dict(symbol=symbol, **edge)), file=sink)
            check_replay(work, binary, out/version, links, out/'replays.jsonl')
            assert sha(binary) == ident
            print('G2 identity: 3 links, 9 cross-rule and 6 edited record rejections, 6 positive replays')

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(single, versions))


if __name__ == '__main__':
    run(*(Path(p).resolve() for p in sys.argv[1:4]), sys.argv[4], sys.argv[5:])
