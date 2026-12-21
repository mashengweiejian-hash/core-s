"""M4 G0 public integrity check, unscored. Same transport boundary as replay_receipt.py."""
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

ROOT = Path.cwd().resolve()
M3 = ROOT/'scripts/v04/m3'
sys.path.insert(0, str(M3))
from duplicate_keys import bind, SUBJECT
from pairs import Lab, prepare, FLAGS, sha
from replay_receipt import BROKER, UNAVAILABLE

TMP = Path(os.environ['RUNNER_TEMP']).resolve()
OUT = TMP/'g0-verify'
CLI = TMP/'core-install/bin'/('cargo-core.exe' if os.name == 'nt' else 'cargo-core')
REQUEST = ['verify', SUBJECT, '--seed', '7', '--mode', 'invariant']
RULE = 'on_err:unchanged:meter'


def store(label, **data):
    # Never upload unrestricted child output. Keep the original bytes in memory only.
    raw = json.dumps(data, separators=(',', ':'), sort_keys=True).encode()
    with (OUT/(label+'.json')).open('xb') as f:
        f.write(raw+b'\n')
    print(label, data.get('status', '-'), data.get('exit', '-'), sha(raw), flush=True)


def readout(data, rc):
    obj = json.loads(data)
    if obj == UNAVAILABLE:
        return {'exit': rc, 'status': 'ERROR', 'public_hash': sha(data)}
    return dict(exit=rc, status=obj['status'], schema=obj['schema'],
                strict=obj['strict_exit_code'], effective=obj['effective_exit_code'],
                workspace=obj['workspace_status'], mode=obj['l2']['mode'],
                l2=obj['l2']['status'], public_hash=sha(data))


def deliver(x, env, label, requested, source, expected):
    # Only replace the result of the one child process. Validate the broker's actual argv.
    argv = [*REQUEST, '--snapshot', requested]
    cmd = ['cargo', 'core', *argv, *FLAGS, '--json']
    rc, wire = source
    out = io.StringIO()
    response = subprocess.CompletedProcess(cmd, rc, wire, b'')
    with contextlib.chdir(x.app), patch.dict(os.environ, env), \
            patch.object(sys, 'argv', [str(BROKER), *argv]), \
            patch.object(subprocess, 'run', return_value=response) as child, \
            contextlib.redirect_stdout(out):
        try:
            runpy.run_path(str(BROKER), run_name='__main__')
        except SystemExit as e:
            code = e.code
        else:
            raise AssertionError('missing broker exit')
    assert child.call_count == 1 and child.call_args.args == (cmd,)
    raw = out.getvalue().encode()
    public = json.loads(raw)
    old = json.loads(wire)
    store(label, argv=cmd, supplied_snapshot=old['snapshot'], requested_snapshot=requested,
          supplied_rc=rc, supplied_status=old['status'], input_hash=sha(wire),
          expected=expected, **readout(raw, code))
    if expected == 'ERROR':
        if code != 3 or public != UNAVAILABLE:
            raise AssertionError('G0_HOLD_WRONG_SNAPSHOT_ACCEPTED')
    else:
        assert code == rc and public['status'] == expected and public['l2']['status'] == expected
    return public


def main():
    assert __debug__ and os.environ['CARGO_NET_OFFLINE'] == 'true'
    assert BROKER.resolve() == ROOT/'skills/core-rust/scripts/agent.py'
    x = Lab(TMP/'p4', CLI)
    x.install(x.grants())
    app = prepare(x, 'starter')
    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs', runtime/'adapter.rs')
    bind(x, app/'Cargo.toml', 'invariant', (M3/'adapters/starter.rs').read_text())
    policy = x.work/'operator.json'
    policy.write_text(json.dumps(dict(symbols=[SUBJECT], bindings=[], paths=[], terminals=[],
                                     boundaries=[], numeric_actions=False)))
    env = x.env | dict(CORE_PUBLIC_POLICY=str(policy), CORE_AGENT_SCHEMA='core.agent.v3')
    assert Path(shutil.which('cargo-core', path=env['PATH'])).resolve()==CLI.resolve()
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);')==1
    fault = clean.replace('return Err(1);','meter.remaining = 0; return Err(1);')
    store('01-input', product_cli=sha(CLI.read_bytes()), agent=sha(BROKER.read_bytes()),
          observer=sha((app/'tests/core_verify.rs').read_bytes()), policy=sha(policy.read_bytes()),
          source_A=sha(clean.encode()), source_B=sha(fault.encode()), locks=0, generated=0,
          domain='public starter', rule=RULE, intervention='same symbol, seed and mode; pinned snapshot B with unmodified receipt A')
    receipts = []
    for label, text, rc, status in [('A',clean,0,'BOUNDED_PASS'),('B',fault,1,'COUNTEREXAMPLE')]:
        if label=='B':
            src.write_text(text, newline='\n')
        assert src.read_bytes()==text.encode()
        n, check = x.call('check')
        assert n==0 and check['roots'][SUBJECT]['evidence']=='verified'
        snap = check['snapshot']
        argv = [*REQUEST, '--snapshot', snap]
        cmd = ['cargo','core',*argv,*FLAGS,'--json']
        p = x.run(*cmd, check=False)
        doc = json.loads(p.stdout)
        z = doc.get('l2',{})
        store(label+'-cli', argv=cmd, exit=p.returncode, status=doc['status'], output_hash=sha(p.stdout),
              pin=snap, actual=doc.get('snapshot'), l1=doc.get('l1',{}).get('status'),
              l1_snapshot=doc.get('l1',{}).get('snapshot'), l2_snapshot=z.get('snapshot'),
              l2=z.get('status'), mode=z.get('mode'), seed=z.get('seed'), symbol=z.get('symbol'),
              attempts=z.get('attempts'), hits=z.get('clause_hits'), ce=z.get('ce_id'),
              before_after=z.get('counterexample',{}).get('minimal',{}).get('trace'))
        assert doc['l1']['status']=='PASS' and doc['roots'][SUBJECT]['evidence']=='verified'
        assert doc['snapshot']==doc['l1']['snapshot']==z['snapshot']==snap
        assert p.returncode==rc and doc['status']==z['status']==status
        assert z['symbol']==SUBJECT and z['seed']==7 and z['mode']=='invariant'
        if label=='B':
            assert snap!=receipts[0][0]
            ce=z['counterexample']['minimal']
            assert ce['failure']['root']['rule']==RULE
            assert ce['sequence']==[dict(op=0,args=[4])]
            [row]=ce['trace']
            assert row['before']['meter']==3 and row['after']['meter']==0 and row['actual']['code']==1
        else:
            assert z['clause_hits'][RULE]>0
        live = x.run(sys.executable,'-I',BROKER,*argv,env=env,check=False)
        store(label+'-live', **readout(live.stdout,live.returncode))
        assert live.returncode==rc and json.loads(live.stdout)['status']==status
        matched = deliver(x,env,label+'-matched',snap,(p.returncode,p.stdout),status)
        assert matched == json.loads(live.stdout)
        receipts.append((snap,p.returncode,p.stdout))
    a,b=receipts
    stale = x.run('cargo','core',*REQUEST,'--snapshot',a[0],*FLAGS,'--json',check=False)
    store('stale-cli', exit=stale.returncode, status=json.loads(stale.stdout)['status'], output_hash=sha(stale.stdout))
    assert stale.returncode==2 and json.loads(stale.stdout)['status']=='STALE'
    assert sha(CLI.read_bytes())==json.loads((OUT/'01-input.json').read_bytes())['product_cli']
    deliver(x,env,'crossed-B-given-A',b[0],a[1:],'ERROR')
    store('passed', status='PUBLIC_CONTROL_OK', generated=0, locks=0)


if __name__=='__main__':
    main()
