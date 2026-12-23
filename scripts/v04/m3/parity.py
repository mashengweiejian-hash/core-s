"""Compare observable transitions on the exact seed-7 search domain."""
from itertools import product
from pathlib import Path
import hashlib
import json
import subprocess
import tomllib


def sequences(ops):
    alphabet = [(i, *args) for i, op in enumerate(ops) for args in product(*op['args'])]
    seed = 7
    mask = 2**64-1
    for _ in range(256):
        sample = []
        for _ in range(6):
            seed = (seed + 0x9e3779b97f4a7c15) & mask
            z = ((seed ^ (seed >> 30))*0xbf58476d1ce4e5b9) & mask
            z = ((z ^ (z >> 27))*0x94d049bb133111eb) & mask
            sample.append(alphabet[(z ^ (z >> 31)) % len(alphabet)])
        yield sample
    for n in range(1, 4):
        yield from product(alphabet, repeat=n)


def observations(lab, lib, light, ops):
    name = tomllib.loads((lib/'Cargo.toml').read_text())['package']['name']
    raw = lab.run('cargo','test','--frozen','--no-run','--test','core_verify',
                  '--message-format=json','-p',name).stdout
    exe, = [r['executable'] for r in map(json.loads, raw.splitlines())
            if r.get('executable') and r['target']['name']=='core_verify']
    seq = list(sequences(ops))
    wire = ''.join(';'.join(' '.join(map(str,a)) for a in s)+'\n' for s in seq)
    protocol = 2 if light else 1
    process = subprocess.run([exe, f'--core-verify-v{protocol}'], input=wire.encode(),
                             cwd=lib, env=lab.env, capture_output=True, check=True, timeout=60)
    frames = map(json.loads, process.stdout.splitlines())
    header = next(frames)
    assert header['ops']==ops and header['protocol']==protocol
    h = hashlib.sha256()
    count = 0
    for actions, rows in zip(seq, frames, strict=True):
        for action, row in zip(actions, rows, strict=True):
            assert row['op']==action[0] and ('expected' in row) != light
            if light:
                assert row['args']==list(action[1:]) and not row['events']
            else:
                assert row['actual']==row['expected']
                extra = dict(row['actual'])
                extra.pop('code')
                assert list(extra.values()) == list(row['after'].values())
            h.update(json.dumps([action,row['before'],row['after'],row['actual']['code']],
                                sort_keys=True).encode())
            count += 1
    return dict(sequences=len(seq), transitions=count, digest=h.hexdigest())


def costs(project, lib, src, sym, rates):
    manifest = (lib/'Cargo.toml').read_text()
    test, = tomllib.loads(manifest)['test']
    assert test['name']=='core_verify' and test['harness'] is False and len(test)==2
    common = ['[[test]]','name = "core_verify"','harness = false']
    clauses = [s for s in src.read_text().splitlines()
               if s.startswith('#[core_contracts::entry') or 'ensures(' in s]
    assert len(clauses)==(8 if project=='credit' else 2)
    places = ['tests/core_verify.rs','Cargo.toml:[[test]]',str(src.relative_to(lib).as_posix()),'verify invocation']
    if project=='credit':
        places.append('../Cargo.toml:members (temporary library projection)')
        common.append('members = ["amount", "wallet"]')
    for mode, stat in rates.items():
        cli = f'cargo core verify {sym} --seed 7 --rules v0.4 --schema core.agent.v3 --json'
        if mode=='invariant':
            cli += ' --mode invariant'
        inputs = common+clauses+[cli]
        stat.update(adapter_lines=stat['lines'],adapter_bytes=stat['bytes'],locations=places,
                    config_lines=len(inputs),config_bytes=len(('\n'.join(inputs)+'\n').encode()))
        stat['lines'] += len(inputs)
        stat['bytes'] += stat['config_bytes']
    assert 4*rates['invariant']['lines']<=3*rates['reference']['lines']
