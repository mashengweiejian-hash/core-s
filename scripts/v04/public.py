"""Replay only the already public v0.3 field ledger using its original SDK and oracle."""
from pathlib import Path
import json
import os
import shutil
import sys

from freeze import OLD, export
from transfer import sha

CASES = '90a1bf94e8521da8b5f4b9b8e3a9a4d63a1d23f46dccf5340076222400b7222b'
TRUTH = 'b7bf6e867876da9e8772dbc70d0c08f2421783e5876fcc0bc28f2803808a4ba6'
DELTA = 'G3.arithmetic.2.outside'


def replay(work, binary, version):
    assert version in ('v0.3', 'v0.4') and __debug__
    work.mkdir(mode=0o700)
    os.environ['M4_HOME'] = str(work)
    export(OLD, work/'archive', 'scripts', 'examples', 'skills', 'crates/core-contracts', 'crates/core-spec')
    sys.path.insert(0, str(work/'archive/scripts/m4'))
    import base
    import trial
    import native
    base.OUT.mkdir()
    base.BIN.parent.mkdir(parents=True)
    shutil.copy2(binary, base.BIN)
    identity = sha(binary)
    os.environ['PATH'] = str(base.BIN.parent) + os.pathsep + os.environ['PATH']
    assert sha(base.BIN) == identity and Path(shutil.which('cargo-core')).samefile(base.BIN)
    seed = bytes.fromhex(base.load(base.HERE/'open.json')['seed'])
    assert base.sha(b'core-s:m4:1:' + seed) == base.load(base.REG)['commitment']

    # The old checker defaulted to v0.2. Use the requested identity throughout G1,
    # retaining the final cross-identity probe as an explicit v0.2 transition.
    class Selected(native.Recorded):
        def core(self, *args, **kwargs):
            if '--rules' in args:
                assert args == ('check', '--rules', 'v0.3', '--cold')
                args = ('check', '--rules', 'v0.2', '--cold')
            self.rules = version
            return super().core(*args, **kwargs)

    native.Recorded = Selected
    original = trial.inspect
    generate = trial.materialize

    def selected(key, pair, *flags, **kwargs):
        return original(key, pair, *(version if f == 'v0.3' else f for f in flags), **kwargs)

    def public_inputs(value):
        cases, truth = generate(value)
        assert sha(base.OUT/'cases.json') == CASES and sha(base.OUT/'truth.json') == TRUTH
        assert truth[DELTA]['code'] == 'UNKNOWN'
        if version == 'v0.4':
            truth = dict(truth)
            truth[DELTA] = dict(truth[DELTA], code='PASS')
        return cases, truth

    trial.inspect = selected
    trial.materialize = public_inputs
    trial.execute(seed)
    assert sha(binary) == sha(base.BIN) == identity
    results = [json.loads(row) for row in (base.OUT/'decisions.jsonl').read_bytes().splitlines()]
    assert len(results) == 102 and all(r['passed'] for r in results)
    delta, = [r['result'] for r in results if r['id'] == DELTA]
    if version == 'v0.3':
        assert any(e['reason'] == 'DYNAMIC_LIMIT' for e in delta['new']['errors'])
    print(version, '102/102', identity)


if __name__ == '__main__':
    replay(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3])
