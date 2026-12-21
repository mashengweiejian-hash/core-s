"""G0 unscored public protocol-2 integrity control. No new domain or private inputs."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path.cwd().resolve()
sys.path.insert(0, str(ROOT/'scripts/v04/m3'))
from duplicate_keys import bind, STARTER, raw, SUBJECT
from pairs import Lab, ROOT as PRODUCT, prepare, sha, FLAGS

TMP = Path(os.environ['RUNNER_TEMP']).resolve()
OUT = TMP/'g0-frames'
CLI = TMP/'core-install/bin'/('cargo-core.exe' if os.name == 'nt' else 'cargo-core')
CAUSE = 'on_err:unchanged:meter'


def write(label, **info):
    blob = json.dumps(info, sort_keys=True, separators=(',', ':')).encode()
    with (OUT/(label+'.json')).open('xb') as f:
        f.write(blob+b'\n')
    print(label, info.get('status', ''), info.get('rc', ''), sha(blob), flush=True)


def observe(x):
    # Collect independently from the test binary, not the checker's interpretation.
    args = ['cargo', 'test', '--frozen', '--no-run', '--test', 'core_verify',
            '--message-format=json', '--target-dir', str(x.work/'witness')]
    build = x.run(*args)
    entries = [json.loads(line) for line in build.stdout.splitlines()]
    [exe] = [Path(j['executable']) for j in entries if j.get('executable')
             and j.get('target', {}).get('name') == 'core_verify']
    p = subprocess.run([exe, '--core-verify-v2'], cwd=x.app, env={},
                       input=b'0 4\n', capture_output=True, timeout=60, check=True)
    header, *lines = p.stdout.splitlines()
    frames = [json.loads(line) for line in lines]
    write('04-independent', rc=p.returncode, program=sha(exe.read_bytes()), request='0 4',
          domain=json.loads(header), wire=sha(p.stdout), frames=frames, count=len(frames))
    assert json.loads(header)['protocol'] == 2 and len(frames) == 2
    for frame, value in zip(frames, (3, 0)):
        assert frame == [dict(op=0, args=[4], before=dict(meter=3), after=dict(meter=value),
                              actual=dict(code=1), events=[])]


def main():
    assert __debug__ and ROOT == PRODUCT and os.environ['CARGO_NET_OFFLINE'] == 'true'
    x = Lab(TMP/'frame-app', CLI)
    x.install(x.grants())
    app = prepare(x, 'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);') == 1
    # Same public stale/current values as duplicate_keys.py. Here two contradictory
    # response lines share a write, rather than two observations sharing a key.
    output = '        println!("[{}]", rows.join(","));'
    pair = r'''        let live = format!("[{}]", rows.join(","));
        if rows.len() == 1 && live.contains(r#""args":[4]"#)
            && live.contains(r#""before":{"meter":3},"after":{"meter":0}"#) {
            let stale = live.replace(r#""after":{"meter":0}"#, r#""after":{"meter":3}"#);
            let bytes = format!("{stale}\n{live}\n");
            io::stdout().lock().write_all(bytes.as_bytes()).unwrap();
        } else {
            println!("{live}");
        }'''
    adapter = raw(STARTER, 'paired')
    assert adapter.count(output) == 1
    bind(x, app/'Cargo.toml', 'invariant', adapter.replace(output, pair))
    frozen = [(p, sha(p.read_bytes())) for p in
              (CLI, app/'Cargo.toml', app/'tests/core_verify.rs', app/'Cargo.lock')]
    write('00-protocol', locked=0, generated=0, subject=SUBJECT, rule=CAUSE,
          fixed=[v for _, v in frozen], shortlex=[dict(op=0, args=[4])],
          expected='single reply per sequence; ambiguous evidence must not pass')

    def check(label, body, key=None):
        src.write_text(clean.replace('return Err(1);', body), newline='\n')
        if label == '05-conflict':
            observe(x)
        request = ['replay',key] if key else ['verify',SUBJECT,'--seed','7','--mode','invariant']
        args = ['cargo','core',*request,*FLAGS,'--json']
        p = x.run(*args, check=False)
        j = json.loads(p.stdout)
        z = j.get('l2', {})
        write(label, argv=args, business=sha(src.read_bytes()), rc=p.returncode,
              strict=j.get('strict_exit_code'), status=j.get('status'), output=sha(p.stdout),
              l1=j.get('l1'), snapshot=j.get('snapshot'), evidence=j['roots'][SUBJECT]['evidence'],
              l2={k:z.get(k) for k in ['status','reason','mode','seed','ce_id','snapshot','scope',
                                         'symbol','original_root','failure','trace','clause_hits','reproduced']},
              minimal=z.get('counterexample',{}).get('minimal'))
        assert all(sha(f.read_bytes()) == h for f,h in frozen)
        assert j['l1']['status']=='PASS' and j['roots'][SUBJECT]['evidence']=='verified'
        assert j['strict_exit_code']==j['effective_exit_code']==p.returncode
        assert j['snapshot']==j['l1']['snapshot']==z['snapshot'] and j['status']==z['status']
        return p.returncode, z

    bad='meter.remaining = 1; return Err(1);'
    rc,z = check('01-detect',bad)
    assert rc==1 and z['status']=='COUNTEREXAMPLE'
    minimal = z['counterexample']['minimal']
    assert minimal['sequence']==[dict(op=0,args=[4])] and minimal['failure']['root']['rule']==CAUSE
    key=z['ce_id']
    [saved] = (app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
    assert 'ce_'+sha(saved.read_bytes())==key
    rc,z=check('02-reproduce',bad,key)
    assert rc==1 and z['reproduced'] and z['ce_id']==key
    rc,z=check('03-valid','return Err(1);',key)
    assert rc==0 and z['status']=='BOUNDED_PASS' and z['ce_id']==key and z['clause_hits']=={CAUSE:1}
    rc,z=check('05-conflict','meter.remaining = 0; return Err(1);',key)
    assert 'ce_'+sha(saved.read_bytes())==key
    if rc==0 or z['status']=='BOUNDED_PASS':
        raise AssertionError('G0_HOLD_CONTRADICTORY_FINAL_RESPONSES_ACCEPTED')
    assert rc==2 and z['status']=='UNKNOWN'
    write('06-cleared', status='INVALID_FRAME_REJECTED', locked=0, generated=0)


if __name__=='__main__':
    main()
