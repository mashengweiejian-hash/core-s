"""Report every interleaved observation. Distinguish the baseline split probe from timed samples."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys

DEPENDENCIES = Counter(('core_contracts', 'core_spec', 'proc_macro2', 'syn', 'quote',
                        'unicode_ident', 'build-script-build', 'build-script-build'))


def audit(path):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert len(rows) == 42
    report = {}
    for count in [1, 2]:
        group = [r for r in rows if r['k'] == count]
        split, = [r for r in group if r['phase'] == 'split']
        assert split['role'] == 'timed'
        assert all(r['verdict'] == split['verdict'] and len(r['verdict']) == count
                   and r['stats']['cargo_checks'] == count and not r['stats']['adapter_builds']
                   for r in group)
        series = [r for r in group if isinstance(r['phase'], int)]
        assert len(series) == 18
        pairs = []
        for i in range(9):
            a, b = series[2*i:2*i+2]
            assert a['phase'] == b['phase'] == i
            if (count + i) % 2:
                a, b = b, a
            assert (a['role'], b['role']) == ('release', 'fast')
            pairs.append([a['ms'], b['ms'], round(a['ms'] - b['ms'], 2)])
        accelerated = [r for r in series if r['role'] == 'fast']
        control = [r for r in series if r['role'] == 'release']
        for r in accelerated + [split]:
            state = 'true' if r['role'] == 'fast' else 'false'
            units = Counter((json.loads(unit), fresh) for unit, fresh in r['units'])
            expected = Counter({(unit, state): n*count for unit, n in DEPENDENCIES.items()})
            expected['meter', 'false'] = count
            assert units == expected, (units, expected)
        a, b = (median(r['ms'] for r in group) for group in [control, accelerated])
        def calls(results):
            return dict(Counter(crate for r in results for crate in r['rustc'] if crate != '___'))
        assert calls(accelerated) == {'meter': 9*count}
        assert calls(control)['meter'] == 9*count
        report[count] = dict(pairs=pairs, baseline=a, replica=b, drop=round(100*(1-b/a), 3),
                             qualified=b <= (2000 if count == 1 else 3200) and 2*b <= a,
                             baseline_calls=calls(control), replica_calls=calls(accelerated),
                             split=split['stages'],
                             medians={s: round(median(r['stages'][s] for r in accelerated), 3)
                                      for s in split['stages']})
    return report


if __name__ == '__main__':
    print(json.dumps(audit(Path(sys.argv[1])), indent=2))
