"""Public regression: capture real replies, then misroute them at the broker's child boundary."""
import contextlib
import copy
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
from pairs import Lab, ROOT, prepare, sha
from replay_receipt import BROKER

OTHER = 'meter::another'
PIN = 's_' + '0' * 64


def run(x):
    x.install(x.grants())
    app = prepare(x, 'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);') == 1
    operator = x.work/'public.json'
    counts = {}
    real = subprocess.run

    def route(label, version, args, previous=None, denied=False):
        cmd = args[0]
        grant = dict(symbols=[SUBJECT, OTHER], bindings=[], paths=[], terminals=[], numeric_actions=False)
        if version == 3:
            grant.update(boundaries=[])
        operator.write_bytes(json.dumps(grant).encode())
        schema = 'core.agent.v'+str(version)
        env = x.env | dict(CORE_PUBLIC_POLICY=str(operator), CORE_AGENT_SCHEMA=schema)
        captured = []

        def child(argv, **kw):
            assert argv[:3] == ['cargo', 'core', cmd]
            assert argv[argv.index('--rules')+1] == ('v0.4' if version == 3 else 'v0.3')
            assert ('--schema' not in argv if version == 1 else argv[argv.index('--schema')+1] == schema)
            p = previous or real(argv, **kw)
            captured.append(p)
            return p

        sink = io.StringIO()
        with contextlib.chdir(app), patch.dict(os.environ, env, clear=True), \
                patch.object(sys, 'argv', [str(BROKER), *args]), \
                patch.object(subprocess, 'run', side_effect=child), contextlib.redirect_stdout(sink):
            try:
                runpy.run_path(str(BROKER), run_name='__main__')
            except SystemExit as stop:
                code = stop.code
            else:
                raise AssertionError('missing exit')
        [p] = captured
        public = json.loads(sink.getvalue())
        assert 'private_marker' not in sink.getvalue()
        if denied:
            assert code == 3 and public == dict(schema='core.public.v'+('3' if version == 3 else '1'),
                                               status='ERROR', code='PUBLIC_VIEW_UNAVAILABLE'), (label, cmd, version)
        else:
            raw = json.loads(p.stdout)
            assert code == p.returncode and code != 3, (label, cmd, version, code, raw['status'])
            assert public['schema'] == schema.replace('agent', 'public')
            assert public['status'] == raw['status'] and public['command'] == cmd
            if version == 3:
                assert 'snapshot' not in sink.getvalue()
        counts[(version, cmd, denied)] = counts.get((version, cmd, denied), 0) + 1
        x.record('binding', schema=schema, command=cmd, label=label, denied=denied, code=code,
                 wire=sha(p.stdout), projection=sha(sink.getvalue().encode()))
        return p

    def check(version, args, code=0):
        cmd = args[0]
        p = route('live', version, args)
        assert p.returncode == code, (cmd, version, p.returncode)
        raw = json.loads(p.stdout)
        pin = [*args, '--snapshot', raw['snapshot']]
        assert route('match', version, pin, p).returncode == code

        def bad(label, path, value):
            obj = copy.deepcopy(raw)
            part = obj
            keys = path.split('.')
            for key in keys[:-1]:
                part = part[key]
            if value is None:
                del part[keys[-1]]
            else:
                part[keys[-1]] = value
            wire = json.dumps(obj).encode()
            route(label, version, pin, subprocess.CompletedProcess([], code, wire), True)

        route('wrong-pin', version, [*args, '--snapshot', PIN], p, True)
        for key, value in [('schema', 'core.agent.v0'), ('command', 'impact' if cmd == 'check' else 'check'),
                           ('snapshot', PIN), ('snapshot', None), ('rules', 'v0.1')]:
            bad('wrong-'+key, key, value)
        for label, wire in [
                ('duplicate', b'{"command":"private_marker",'+p.stdout.lstrip()[1:]),
                ('unicode', br'{"\u0073napshot":"private_marker",'+p.stdout.lstrip()[1:]),
                ('nested', None)]:
            if label == 'nested':
                doc = copy.deepcopy(raw)
                doc['diagnostics'].append(dict(severity='warning', message='hidden-token'))
                wire = json.dumps(doc).encode().replace(b'"hidden-token"', br'{"a":"private_marker","\u0061":2}')
            assert json.loads(wire)['status'] == raw['status']
            route(label, version, pin, subprocess.CompletedProcess([], code, wire), True)
        if cmd in ('query', 'impact'):
            route('different-allowed-target', version, [cmd, OTHER], p, True)
            bad('missing-id', 'result.id', None)
        if cmd in ('verify', 'replay'):
            for field in ('l1.snapshot', 'l2.snapshot'):
                bad('split-'+field, field, PIN)
                bad('missing-'+field, field, None)
            bad('l1-status', 'l1.status', 'UNKNOWN')
        if cmd == 'verify':
            route('seed', version, ['verify', SUBJECT, '--seed', '8', *args[4:]], p, True)
            route('symbol', version, ['verify', OTHER, *args[2:]], p, True)
            for key, value in [('seed', None), ('seed', 7.0), ('seed', True), ('symbol', OTHER),
                               ('mode', 'reference' if '--mode' in args else 'invariant')]:
                bad('l2-'+key, 'l2.'+key, value)
            if version == 3:
                route('mode', version, args[:4] if '--mode' in args else args+['--mode', 'invariant'], p, True)
            if code == 0:
                bad('protocol', 'l2.domain.protocol', 1 if '--mode' in args else 2)
                bad('domain', 'l2.domain.ops', [])
            if code == 1:
                bad('record-integrity', 'l2.counterexample.minimal.sequence', [])
                for key, value in [('snapshot', PIN), ('seed', 8), ('symbol', OTHER), ('schema', 'core.ce.v0')]:
                    bad('record-'+key, 'l2.counterexample.'+key, value)
        if cmd == 'replay':
            route('other-ce', version, ['replay', 'ce_'+'f'*64], p, True)
            bad('generation', 'l2.scope', 'generated_sequences')
        return p

    for version in (2, 1, 3):
        check(version, ['check'])
        if version != 2:
            for cmd in ('query', 'impact'):
                check(version, [cmd, SUBJECT])
    for version, mode in ((1, 'reference'), (3, 'reference'), (3, 'invariant')):
        argv = ['verify', SUBJECT, '--seed', '7']
        if mode == 'invariant':
            (app/'tests/runtime').mkdir()
            shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs', app/'tests/runtime/adapter.rs')
            bind(x, app/'Cargo.toml', mode, (HERE/'adapters/starter.rs').read_text())
            argv += ['--mode', mode]
        a = check(version, argv)
        src.write_text(clean.replace('return Err(1);', 'meter.remaining = 0; return Err(1);'), newline='\n')
        b = check(version, argv, 1)
        first, second = json.loads(a.stdout), json.loads(b.stdout)
        assert first['snapshot'] != second['snapshot']
        assert first['status'] == 'BOUNDED_PASS' and second['status'] == 'COUNTEREXAMPLE'
        stale = route('live-stale', version, argv+['--snapshot', first['snapshot']])
        assert stale.returncode == 2 and json.loads(stale.stdout)['status'] == 'STALE'
        route('A-for-B', version, argv+['--snapshot', second['snapshot']], a, True)
        route('B-for-A', version, argv+['--snapshot', first['snapshot']], b, True)
        replay = ['replay', second['l2']['ce_id']]
        check(version, replay, 1)
        src.write_text(clean, newline='\n')
        check(version, replay)
    x.record('complete', broker=sha(BROKER.read_bytes()), cli=sha(x.cli.read_bytes()),
             rows=[[*key, n] for key, n in sorted(counts.items())], total=sum(counts.values()))


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]), Path(sys.argv[2])))
