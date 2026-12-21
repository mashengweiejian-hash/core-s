"""Unscored G0 preflight. Public M3 starter, protocol 2, no hidden inputs.

PLAN 4.1.2 / GATES G3.4: a never-triggered condition must not receive
BOUNDED_PASS. No assertion about the business correctness of returning Ok.
The native observer does not consume adapter frames or verifier output.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib

ROOT = Path.cwd()
TEMP = Path(os.environ['RUNNER_TEMP'])
OUT = TEMP/'public-audit'
CLI = TEMP/'core-install/bin/cargo-core'
PRODUCT = '904c0cb01bf03bbe006b2e7742e48c665328b8b2'
TREE = 'c7c2e1e0d58052d36e4b70196605a02e29a91424'
BASE = '867d4cb140593c4f7122aabd991883feb4cae2ae'
M3 = ROOT/'scripts/v04/m3'
sys.path.insert(0, str(M3))
from duplicate_keys import Lab, SUBJECT, bind, prepare

RULE = 'on_err:unchanged:meter'
FLAGS = ['--rules', 'v0.4', '--schema', 'core.agent.v3', '--json']
VERIFY = ['verify', SUBJECT, '--seed', '7', '--mode', 'invariant']
ORACLE = """use meter::{Meter, spend};
fn main() {
    let mut errors = 0u32;
    let mut changed_errors = 0u32;
    for balance in 0..=u8::MAX {
        for n in 0..=u8::MAX {
            let mut m = Meter { remaining: balance };
            if spend(&mut m, n).is_err() {
                errors += 1;
                changed_errors += u32::from(m.remaining != balance);
            }
        }
    }
    let mut m = Meter { remaining: 3 };
    let outcome = spend(&mut m, 4);
    println!("{} {} {} {} {}", 3, outcome.err().unwrap_or(0), m.remaining, errors, changed_errors);
}
"""

def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(name, obj):
    b = obj if isinstance(obj, bytes) else (json.dumps(obj, sort_keys=True, indent=2)+'\n').encode()
    assert not re.search(rb'(?i)(?:/home/|/Users/|/Volumes/|/tmp/|/private/|authorization:|bearer |github_pat_|gh[oprsu]_|X-Amz-Signature=|[?&]sig=)', b)
    assert str(ROOT).encode() not in b and str(TEMP).encode() not in b
    with (OUT/name).open('xb') as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())


def cmd(cwd, *args, env=None, strict=True):
    p = subprocess.run(args, cwd=cwd, capture_output=True, env=env, timeout=300)
    if strict and p.returncode:
        save('command-error.json', dict(tool=Path(args[0]).name, step=args[1], exit=p.returncode,
             codes=sorted(set(re.findall(r'\bE[0-9]{4}\b', p.stderr.decode(errors='replace'))))))
        raise RuntimeError('public control command failed')
    return p


def observe(lab, tag):
    # Build the exact same library as a path dependency, without a test adapter.
    # Each version has an independent Cargo graph and a new target directory.
    path = lab.app.parent/('observer-'+tag)
    path.mkdir()
    (path/'Cargo.toml').write_text("""[workspace]
[package]
name = "native-observer"
version = "0.0.0"
edition = "2021"
publish = false
[dependencies]
meter = { path = "../starter", version = "=0.3.0" }
[[bin]]
name = "native-observer"
path = "oracle.rs"
""")
    (path/'oracle.rs').write_text(ORACLE)
    cmd(path, 'cargo', 'generate-lockfile', '--offline', env=lab.env)
    packages = tomllib.loads((path/'Cargo.lock').read_text())['package']
    [local] = [p for p in packages if p['name']=='native-observer']
    packages.remove(local)
    assert local['dependencies']==['meter']
    assert packages == tomllib.loads((lab.app/'Cargo.lock').read_text())['package']
    p = cmd(path, 'cargo', 'run', '--frozen', '--quiet', '--bin', 'native-observer', env=lab.env)
    before, code, after, errors, writes = map(int, p.stdout.split())
    data = dict(before=before, code=code, after=after, combinations=65536, errors=errors,
                writes_on_error=writes, source=sha((lab.app/'src/lib.rs').read_bytes()))
    save(tag+'.oracle.json', data)
    return before, code, after, errors, writes


def identity(app):
    return {p.relative_to(app).as_posix():sha(p.read_bytes())
            for p in [app/'Cargo.toml',app/'Cargo.lock',*sorted((app/'tests').rglob('*.rs'))]}


def main():
    assert __debug__ and os.environ['CARGO_NET_OFFLINE']=='true'
    assert cmd(ROOT,'git','rev-parse','HEAD','HEAD^{tree}','v0.3.0^{commit}').stdout.decode().split()==[PRODUCT,TREE,BASE]
    assert Path(shutil.which('cargo-core')).resolve()==CLI.resolve()
    compiler = cmd(ROOT,'rustc','-vV').stdout.decode()
    assert 'host: x86_64-unknown-linux-gnu' in compiler
    program = sha(CLI.read_bytes())
    lab = Lab(TEMP/'public-lab', CLI)
    lab.install(lab.grants())
    app = prepare(lab,'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);')==1
    mistake = 'meter.remaining = 0; return Err(1);'
    assert mistake in (M3/'pairs.py').read_text()
    broken = clean.replace('return Err(1);',mistake)
    # Same state and input as the repaired control. Change only the Ok/Err exit.
    inactive = clean.replace('return Err(1);','return Ok(());')
    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs',runtime/'adapter.rs')
    bind(lab, app/'Cargo.toml', 'invariant', (M3/'adapters/starter.rs').read_text())
    fixed = identity(app)
    save('binding.toml',(app/'Cargo.toml').read_bytes())
    save('adapter.rs',(app/'tests/core_verify.rs').read_bytes())
    save('oracle.rs',ORACLE.encode())
    save('preflight.json',dict(candidate=PRODUCT,tree=TREE,base=BASE,controller=os.environ['GITHUB_SHA'],
         run=os.environ['GITHUB_RUN_ID'],compiler=compiler,cli=program,inputs=fixed,rule=RULE,
         thresholds='PLAN 4.1.2, GATES G3.4',scored=False,locks=0,holdout=0))

    def run(name, args, expected):
        assert identity(app)==fixed and sha(CLI.read_bytes())==program
        command = ['cargo','core',*args,*FLAGS]
        t = time.monotonic_ns()
        p = cmd(app,*command,env=lab.env,strict=False)
        elapsed = (time.monotonic_ns()-t)//1000
        # Exact, public-only response before the independent comparison.
        save(name+'.response.json',p.stdout)
        b = json.loads(p.stdout)
        z = b['l2']
        row = dict(name=name,command=command,input=sha(src.read_bytes()),expected=expected,
                   output=sha(p.stdout),exit=p.returncode,status=b['status'],reason=z.get('reason'),
                   snapshot=z.get('snapshot'),l1=b['l1']['status'],root=b['roots'][SUBJECT]['evidence'],
                   hits=z.get('clause_hits'),observed=z.get('observed_exits'),id=z.get('ce_id'),
                   strict=b['strict_exit_code'],effective=b['effective_exit_code'],elapsed_us=elapsed)
        save(name+'.json',row)
        assert identity(app)==fixed and sha(CLI.read_bytes())==program
        assert b['schema']=='core.agent.v3' and row['l1']=='PASS' and row['root']=='verified'
        assert not b['waived'] and row['strict']==row['effective']==p.returncode
        assert b['status']==z['status']
        if z['status'] in ('BOUNDED_PASS','COUNTEREXAMPLE'):
            assert z['mode']=='invariant' and z['ids']==[RULE] and z['reference_checked'] is False
        print(name,p.returncode,z['status'],z.get('reason'),z.get('clause_hits'),flush=True)
        return p.returncode,z

    def variant(name,body,expect):
        src.write_text(body,newline='\n')
        save(name+'.lib.rs',src.read_bytes())
        facts = observe(lab,name)
        assert facts==expect,(name,facts)

    variant('broken',broken,(3,1,0,32640,32385))
    rc,z = run('01-fault',VERIFY,'COUNTEREXAMPLE')
    assert rc==1 and z['status']=='COUNTEREXAMPLE'
    ce = z['counterexample']
    assert ce['schema']=='core.ce.v2' and ce['ids']==[RULE]
    assert ce['minimal']['failure']['root']['rule']==RULE
    assert ce['minimal']['sequence']==[{'op':0,'args':[4]}]
    assert ce['shrink']['confirmed'] and ce['shrink']['shortlex_minimum']
    key = z['ce_id']
    replay = ['replay',key]
    [stored] = (app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
    blob = stored.read_bytes()
    assert json.loads(blob)==ce and key=='ce_'+sha(blob)
    save('original.ce.json',blob)
    rc,z = run('02-reproduce',replay,'COUNTEREXAMPLE')
    assert rc==1 and z['reproduced'] and z['ce_id']==key and z['clause_hits']=={RULE:1}
    variant('fixed',clean,(3,1,3,32640,0))
    rc,z = run('03-fixed-replay',replay,'BOUNDED_PASS')
    assert rc==0 and z['ce_id']==key and z['clause_hits']=={RULE:1} and not z['reproduced']
    rc,z = run('04-fixed-verify',VERIFY,'BOUNDED_PASS')
    assert rc==0 and z['clause_hits'][RULE]>0
    variant('inactive',inactive,(3,0,3,0,0))
    rc,z = run('05-inactive-verify',VERIFY,'UNKNOWN')
    assert rc==2 and z['status']=='UNKNOWN' and z['reason']=='UNEXERCISED_CLAUSE'
    assert stored.read_bytes()==blob
    rc,z = run('06-inactive-replay',replay,'no bounded pass without a triggered clause')
    assert stored.read_bytes()==blob
    if z['status']=='BOUNDED_PASS':
        assert rc==0 and z['ce_id']==key and z['clause_hits']=={}
        assert z['observed_exits']=={'on_ok':1} and z['scope']=='saved_sequence_only'
        assert z['sequence']==ce['minimal']['sequence'] and not z['reproduced']
        save('decision.json',dict(decision='HOLD',reason='REPLAY_WITHOUT_TRIGGER',
             rule=RULE,ce_id=key,exits=z['observed_exits'],hits=z['clause_hits'],
             same_record=True,locks=0,holdout=0,measurements=0))
        raise SystemExit(2)
    assert rc==2 and z['status']=='UNKNOWN'
    save('decision.json',dict(decision='PUBLIC_CONTROL_OK',locks=0,holdout=0))


if __name__ == '__main__':
    main()
