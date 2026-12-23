"""Public broker checks on two live, content-addressed starter records per mode."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from unittest.mock import patch

from duplicate_keys import bind, HERE, SUBJECT
from pairs import Lab, prepare, ROOT, sha

BROKER = ROOT/'skills/core-rust/scripts/agent.py'
PASS, FAIL = 'BOUNDED_PASS', 'COUNTEREXAMPLE'
UNAVAILABLE = dict(schema='core.public.v3', status='ERROR', code='PUBLIC_VIEW_UNAVAILABLE')
MISSING = 'ce_' + '0'*64


def route(app, env, request, wire, rc, snapshot=None):
    """Run the original entry point. Supply only its child process receipt."""
    argv = ['replay', request]
    if snapshot:
        argv += ['--snapshot', snapshot]
    expected = ['cargo', 'core', *argv, '--rules', 'v0.4', '--schema', 'core.agent.v3', '--json']
    stdout = io.StringIO()
    reply = subprocess.CompletedProcess(expected, rc, wire, b'')
    with contextlib.chdir(app), patch.dict(os.environ, env), \
            patch.object(sys, 'argv', [str(BROKER), *argv]), \
            patch.object(subprocess, 'run', return_value=reply) as child, \
            contextlib.redirect_stdout(stdout):
        try:
            runpy.run_path(str(BROKER), run_name='__main__')
        except SystemExit as stopped:
            code = stopped.code
        else:
            raise AssertionError('missing broker exit')
    assert child.call_count == 1 and child.call_args.args == (expected,)
    raw = stdout.getvalue().encode()
    return code, json.loads(raw), raw


def exercise(x, mode, clean, env):
    def create(change, inputs):
        src.write_text(clean.replace('return Err(1);', change), newline='\n')
        args = ['verify', SUBJECT, '--seed', '7']
        if mode == 'invariant':
            args += ['--mode', mode]
        rc, result = x.call(*args)
        assert rc == 1 and result['status'] == FAIL
        key = result['l2']['ce_id']
        [file] = (x.app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
        data = file.read_bytes()
        assert key == 'ce_'+sha(data)
        saved = json.loads(data)
        assert saved['minimal']['sequence'] == [dict(op=0, args=[n]) for n in inputs]
        assert saved['schema'] == ('core.ce.v2' if mode == 'invariant' else 'core.ce.v1')
        return key, file

    def capture(key, rc, status):
        p = x.run('cargo', 'core', 'replay', key, '--rules', 'v0.4',
                  '--schema', 'core.agent.v3', '--json', check=False)
        doc = json.loads(p.stdout)
        assert p.returncode == rc and doc['status'] == doc['l2']['status'] == status
        assert doc['l1']['status'] == 'PASS' and doc['roots'][SUBJECT]['evidence'] == 'verified'
        if status == 'UNKNOWN':
            assert 'ce_id' not in doc['l2']
        else:
            assert doc['l2']['ce_id'] == key and doc['l2'].get('mode', 'reference') == mode
        return p.stdout

    def expect(label, requested, wire, child_rc, code=3, status='ERROR', snapshot=None):
        actual, public, raw = route(x.app, env, requested, wire, child_rc, snapshot)
        x.record('receipt', label=label, mode=mode, child=child_rc, exit=actual,
                 status=public.get('status'), request=requested, input=sha(wire), output=sha(raw))
        assert actual == code and public['status'] == status and public['schema'] == 'core.public.v3', label
        if code == 3:
            assert public == UNAVAILABLE, label
        else:
            assert public['command'] == 'replay' and public['l2']['status'] == status
            assert public['strict_exit_code'] == public['effective_exit_code'] == code
            if status in (PASS, FAIL):
                assert public['l2']['mode'] == mode
        assert not any(k in raw for k in (a.encode(), b.encode(), requested.encode(), b'snapshot', b'private_marker'))
        return public

    src = x.app/'src/lib.rs'
    a, file_a = create('meter.remaining = 0; return Err(1);', [4])
    b, file_b = create('if meter.remaining == 2 { meter.remaining = 0; } return Err(1);', [1, 4])
    assert a != b and MISSING not in (a, b)
    good = capture(a, 0, PASS)
    bad = capture(b, 1, FAIL)
    first, second = json.loads(good), json.loads(bad)
    snapshot = first['snapshot']
    assert snapshot == second['snapshot']
    assert first['l2']['reproduced'] is False and second['l2']['reproduced'] is True
    assert first['l2']['original_root'] == second['l2']['original_root']
    assert second['l2']['failure']['step'] == 1
    x.record('sources', mode=mode, a=a, b=b, snapshot=snapshot, passed=sha(good), failed=sha(bad))

    for label, key, frame, rc, state in [('A', a, good, 0, PASS), ('B', b, bad, 1, FAIL)]:
        public = expect(label+'-matched', key, frame, rc, rc, state)
        # Also exercise the real command and policy file, without a substituted transport.
        p = x.run(sys.executable, '-I', BROKER, 'replay', key, '--snapshot', snapshot,
                  env=env, check=False)
        assert p.returncode == rc and json.loads(p.stdout) == public
        x.record('live', label=label, mode=mode, exit=rc, status=state, output=sha(p.stdout))
        expect(label+'-pinned', key, frame, rc, rc, state, snapshot)
        other = a if key == b else b
        expect(label+'-crossed', other, frame, rc)
        expect(label+'-wrong-snapshot', key, frame, rc, snapshot='s_'+'0'*64)
        for reason, value in [('missing', None), ('invalid', 'private_marker'), ('typed', [key])]:
            changed = json.loads(frame)
            if reason == 'missing':
                del changed['l2']['ce_id']
            else:
                changed['l2']['ce_id'] = value
            expect(label+'-'+reason, key, json.dumps(changed).encode(), rc)
        # Last-wins decoding would let the requested address mask another address.
        plain = json.dumps(json.loads(frame))
        field = '"ce_id": "'+key+'"'
        assert plain.count(field) == 1
        pair = '"ce_id": "'+other+'", '+field.replace('ce_id', r'\u0063e_id')
        expect(label+'-duplicate', key, plain.replace(field, pair).encode(), rc)
        mismatch = json.loads(frame)
        mismatch['l2']['snapshot'] = 's_'+'0'*64
        expect(label+'-inconsistent', key, json.dumps(mismatch).encode(), rc)

    unknown = capture(MISSING, 2, 'UNKNOWN')
    expect('no-record', MISSING, unknown, 2, 2, 'UNKNOWN')
    unbound = json.loads(unknown)
    unbound['l2']['ce_id'] = a
    expect('error-mismatch', MISSING, json.dumps(unbound).encode(), 2)
    unbound['l2'].pop('ce_id')
    unbound['l2'].update(mode='private_marker', symbol=SUBJECT)
    expect('error-mode', MISSING, json.dumps(unbound).encode(), 2)
    assert a == 'ce_'+sha(file_a.read_bytes()) and b == 'ce_'+sha(file_b.read_bytes())


def run(x):
    x.install(x.grants())
    app = prepare(x, 'starter')
    clean = (app/'src/lib.rs').read_text()
    assert clean.count('return Err(1);') == 1
    policy = x.work/'operator.json'
    policy.write_text(json.dumps(dict(symbols=[SUBJECT], bindings=[], paths=[], terminals=[],
                                      boundaries=[], numeric_actions=False)))
    env = x.env | dict(CORE_PUBLIC_POLICY=str(policy), CORE_AGENT_SCHEMA='core.agent.v3')
    exercise(x, 'reference', clean, env)
    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs', runtime/'adapter.rs')
    bind(x, app/'Cargo.toml', 'invariant', (HERE/'adapters/starter.rs').read_text())
    exercise(x, 'invariant', clean, env)
    x.record('replay-receipt-complete', binary=sha(x.cli.read_bytes()), broker=sha(BROKER.read_bytes()))


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]), Path(sys.argv[2])))
