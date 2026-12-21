"""Public replay controls. Use only temporary starter copies and their own CE stores."""
from pathlib import Path
import json
import shutil
import sys

from duplicate_keys import bind, DRIVE, HERE, SUBJECT
from pairs import Lab, ROOT, prepare, sha

ERROR = 'on_err:unchanged:meter'
EXTRA = 'always:range:meter:0:3'
EMPTY = 'NO_REPLAY_COVERAGE'
BAD = 'INVALID_RECORD'
PASS = 'BOUNDED_PASS'
FAIL = 'COUNTEREXAMPLE'


def check(x, label, expected, key=None):
    args = ['replay', key] if key else ['verify', SUBJECT, '--seed', '7', '--mode', 'invariant']
    code, doc = x.call(*args)
    result = doc['l2']
    status = {PASS: 0, FAIL: 1}.get(expected, 2)
    details = dict(exit=code, command=args[0], status=doc['status'], reason=result.get('reason'),
                   hits=result.get('clause_hits'), reproduced=result.get('reproduced'),
                   different=result.get('different_failure'), snapshot=doc['snapshot'],
                   ce_id=key or result.get('ce_id'))
    x.record(label, **details)
    assert doc['l1']['status']=='PASS' and doc['roots'][SUBJECT]['evidence']=='verified'
    assert code==status and doc['status']==result['status']==(expected if code!=2 else 'UNKNOWN'), details
    if code==2:
        assert result['reason']==expected and not doc['waived'], details
        assert not {'counterexample','ce_id','evidence','reproduced'} & result.keys()
    else:
        assert result['mode']=='invariant' and result['reference_checked'] is False
        if key:
            assert result['ce_id']==key and result['scope']=='saved_sequence_only'
    return result


def forged(x, path, data, label, mutate):
    # Recompute the content address: rejection must survive a valid new hash.
    obj = json.loads(data)
    mutate(obj)
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()
    key = 'ce_' + sha(raw)
    assert key!=path.stem
    with path.with_name(key+'.json').open('xb') as f:
        f.write(raw)
    check(x, label, BAD, key)


def run(x):
    x.install(x.grants())
    app = prepare(x, 'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);')==1
    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs',runtime/'adapter.rs')

    def business(text):
        src.write_text(clean.replace('return Err(1);',text), newline='\n')

    bind(x,app/'Cargo.toml','invariant',(HERE/'adapters/starter.rs').read_text())
    business('meter.remaining = 0; return Err(1);')
    z = check(x,'mutation',FAIL)
    key = z['ce_id']
    minimal = z['counterexample']['minimal']
    assert minimal['sequence']==[dict(op=0,args=[4])] and minimal['failure']['root']['rule']==ERROR
    [path] = (app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
    data = path.read_bytes()
    assert key=='ce_'+sha(data)
    assert check(x,'same-cause',FAIL,key)['reproduced']
    business('meter.remaining = 0; return Err(9);')
    other = check(x,'different-cause',FAIL,key)
    assert other['different_failure'] and not other['reproduced']
    business('return Ok(());')
    check(x,'unused-verify','UNEXERCISED_CLAUSE')
    check(x,'zero-hit',EMPTY,key)
    business('return Err(1);')
    ok = check(x,'repaired',PASS,key)
    assert ok['clause_hits']=={ERROR:1} and not ok['reproduced']
    assert check(x,'repaired-verify',PASS)['clause_hits'][ERROR]>0

    forged(x,path,data,'missing-root',lambda r:r['minimal']['failure'].pop('root'))
    forged(x,path,data,'missing-rule',lambda r:r['minimal']['failure']['root'].pop('rule'))
    forged(x,path,data,'unknown-rule',lambda r:r['minimal']['failure']['root'].update(rule='on_err:unchanged:other'))
    forged(x,path,data,'wrong-action',lambda r:r['minimal']['failure'].update(step=1))
    assert path.read_bytes()==data

    multi = DRIVE.replace('FAULT','false').replace('&[],',f'&["{EXTRA}"],')
    assert EXTRA in multi
    bind(x,app/'Cargo.toml','invariant',multi)
    business('meter.remaining = 0; return Err(1);')
    z = check(x,'two-clauses',FAIL)
    assert z['ids']==[ERROR,EXTRA]
    key = z['ce_id']
    [path] = (app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
    business('return Ok(());')
    check(x,'only-unrelated-hit',EMPTY,key)
    business('return Err(1);')
    assert check(x,'both-hit',PASS,key)['clause_hits']=={ERROR:1,EXTRA:1}

    def substitute(r):
        for part in ('original','minimal'):
            r[part]['failure']['root']['rule']=EXTRA
    forged(x,path,path.read_bytes(),'bound-but-substituted',substitute)

    # [1,4] fails at action 1. Even a hit for the same rule at action 0
    # cannot excuse changing action 1 to a success exit.
    business('if meter.remaining == 2 { meter.remaining = 0; } return Err(1);')
    z = check(x,'two-step-mutation',FAIL)
    minimal = z['counterexample']['minimal']
    assert minimal['sequence']==[dict(op=0,args=[n]) for n in (1,4)]
    assert minimal['failure']['step']==1 and minimal['failure']['root']['rule']==ERROR
    key = z['ce_id']
    src.write_text(clean.replace('if amount > meter.remaining {',
        'if amount == 1 { return Err(1); } if amount > meter.remaining {')
        .replace('return Err(1);\n    }','return Ok(());\n    }'), newline='\n')
    check(x,'same-clause-wrong-step',EMPTY,key)
    business('return Err(1);')
    assert check(x,'two-step-repaired',PASS,key)['clause_hits']=={ERROR:1,EXTRA:2}
    x.record('replay-coverage-complete',binary=sha(x.cli.read_bytes()))


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
