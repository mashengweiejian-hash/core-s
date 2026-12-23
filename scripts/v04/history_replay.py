"""Additional binding tests in disposable workspaces. Never edit a scored record."""
from pathlib import Path
import json
import os
import subprocess
import tempfile

from history_identity import canonical, digest, read, tag
from transfer import sha


def stage(work, root):
    files = read(work/'source/scripts/regression/projects.json')
    for name, txt in files.items():
        if name == 'Cargo.toml' or name.startswith(('crates/', 'queue-demo/', 'latch-demo/')):
            dest = root/name
            assert dest.resolve().is_relative_to(root)
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_bytes(txt.encode())
    return dict(os.environ, CARGO_NET_OFFLINE='true', CARGO_TARGET_DIR=str(root/'target'))


def check_replay(work, binary, folder, links, receipt):
    original = sha(binary)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve(strict=True)
        env = stage(work, root)
        for symbol, edge in links.items():
            cwd = root/(symbol.split('::')[0]+'-demo')
            path = root/'target/core/v1'/digest(str(cwd))/'counterexamples'
            path.mkdir(parents=True, exist_ok=True)
            ce = edge['ce_id']
            record = read(folder/(ce+'.json'))
            assert ce == 'ce_'+tag(record) and record['identity'] == edge['identity']
            saved = path/(ce+'.json')
            saved.write_text(canonical(record))

            def probe(label, rules, key, reason=None):
                cmd = [binary, 'replay', key, '--rules', rules, '--json']
                result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=300)
                doc = json.loads(result.stdout)
                l2 = doc['l2']
                row = dict(case=label, symbol=symbol, rules=rules, ce_id=key,
                           exit=result.returncode, l1=doc['l1']['status'], status=doc['status'],
                           reason=l2.get('reason'), snapshot=doc['snapshot'],
                           origin=l2.get('origin_snapshot'), attempts=l2.get('attempts'))
                with receipt.open('a') as stream:
                    print(canonical(row), file=stream)
                assert original == sha(binary) and row['l1'] == 'PASS', label
                if reason:
                    assert result.returncode == 2 and doc['status'] == l2['status'] == 'UNKNOWN', label
                    assert l2['reason'] == reason and 'attempts' not in l2, label
                else:
                    assert result.returncode == 0 and doc['status'] == l2['status'] == 'BOUNDED_PASS'
                    assert l2['ce_id'] == ce and l2['attempts'] == 1 and not l2['failure']
                    assert l2['origin_snapshot'] == record['snapshot']
                    assert l2['original_root'] == record['minimal']['failure']['root']
                    assert l2['sequence'] == record['minimal']['sequence']

            probe('same', 'v0.4', ce)
            for version in ('v0.1', 'v0.2', 'v0.3'):
                probe('cross', version, ce, 'REPLAY_BINDING_CHANGED')
            # Separate reader integrity from semantic binding. Re-address the
            # edited record to get past the content check in the second test.
            edited = dict(record, identity=digest(record['identity']))
            other = 'ce_'+tag(edited)
            assert other != ce
            saved.write_text(canonical(edited))
            probe('tamper-original-id', 'v0.4', ce, 'INVALID_RECORD')
            saved.rename(path/(other+'.json'))
            probe('tamper-readdressed', 'v0.4', other, 'REPLAY_BINDING_CHANGED')
            saved.write_text(canonical(record))
            probe('restored', 'v0.4', ce)
    assert len(receipt.read_text().splitlines()) == 7 * len(links)
