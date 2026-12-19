"""Construct v0.4 expectations from authenticated v0.3 rows, before scoring."""
from copy import deepcopy
import json
import sys

from history_identity import SUBJECTS, identities, materials, read, tag, check_links


def projection(compare, obj):
    return obj if sys.platform == 'darwin' else compare.portable(obj)


def versioned(rows, before, after):
    # Only change the *expected* records. Verify old bindings and all joins.
    result = deepcopy(rows)
    seen = set()
    for symbol, (group, label, _) in SUBJECTS.items():
        names = [label, 'same-seed'] if label == 'atomic' else [label]
        key = result[group+'/'+label]['response']['l2']['ce_id']
        assert key not in seen and key.startswith('ce@')
        seen.add(key)
        disk = result[key]
        assert disk['symbol'] == symbol and disk['identity'] == before[symbol]
        for name in names:
            l2 = result[group+'/'+name]['response']['l2']
            assert l2['ce_id'] == key and l2['counterexample'] == disk
            l2['counterexample']['identity'] = after[symbol]
        disk['identity'] = after[symbol]
    assert len(seen) == 3
    assert sum(tag(rows[k]) != tag(result[k]) for k in rows) == 7
    return result


def expected_rows(work, compare, expected, version):
    # Bind the template to the immutable historical ledger on this platform.
    log = work/'released'
    old_cli = read(log/version/'pilot.json')['sha256']
    a, b = compare.load(log, version, old_cli)
    rows = {k: projection(compare, v) for k, v in (a | b).items()}
    assert {k: compare.tag(v) for k, v in rows.items()} == expected
    return rows


def prepare(work, out, compare, frozen):
    bindings = materials(work)
    all_ids = {rule: identities(bindings, rule) for rule in ('v0.1','v0.2','v0.3','v0.4')}
    assert len({v for group in all_ids.values() for v in group.values()}) == 12
    for rule in ('v0.1','v0.2','v0.3'):
        check_links(work/'released'/rule, all_ids[rule])
    rows = expected_rows(work, compare, frozen, 'v0.3')
    future = versioned(rows, all_ids['v0.3'], all_ids['v0.4'])
    ledger = {k: compare.tag(v) for k, v in future.items()}
    with (out/'bindings.jsonl').open('x') as fp:
        for rule, group in all_ids.items():
            for symbol, identity in group.items():
                print(json.dumps(dict(rule=rule, symbol=symbol, identity=identity)), file=fp)
    with (out/'expected-v04.jsonl').open('x') as fp:
        for key, value in ledger.items():
            print(json.dumps(dict(case=key, original=frozen[key], expected=value)), file=fp)
    return future, ledger, all_ids['v0.4']


# Only stable protocol keys and positions can be emitted as path segments.
# Do not log untrusted keys, values, Rust messages, local paths or source.
SAFE = frozenset("""
response diagnostics code path reason message primary secondary source rules command
exit l1 l2 status identity original minimal root failure sequence trace counterexample
ce_id attempts seed snapshot origin_snapshot evidence coverage symbol clause_hits
reproduced different_failure status cache executed reused read invalidated added
visited published schema before after observation expected actual result args fields
domain original_root pending_l2 argv op command shrink clauses slot bank state events
""".split())


def differences(left, right, path='$'):
    if type(left) != type(right):
        yield path, 'type'
    elif isinstance(left, dict):
        for key in sorted(left.keys() | right.keys()):
            sub = path+'.'+(key if key in SAFE else 'key-'+tag(key)[:12])
            if key not in left or key not in right:
                yield sub, 'extra' if key not in left else 'missing'
            else:
                yield from differences(left[key], right[key], sub)
    elif isinstance(left, list):
        if len(left) != len(right):
            yield path, 'length'
        for i, (a, b) in enumerate(zip(left, right)):
            yield from differences(a, b, f'{path}[{i}]')
    elif tag(left) != tag(right):
        yield path, 'value'


def write_diff(out, version, key, diffs):
    with (out/(version+'.diff.jsonl')).open('a') as fp:
        for path, kind in diffs:
            print(json.dumps(dict(case=key, path=path, difference=kind)), file=fp)
