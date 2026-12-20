"""Public M3 regression only. Isolated invoice-import copies, no hidden inputs."""
import copy
import json
from pathlib import Path
import shutil
import sys

from clean_preview import attach, calibrate, observe
from views import Lab, DEB, QUO, FLAGS, ROOT, sha

HERE = Path(__file__).resolve().parent
AGENT = ROOT/'skills/core-rust/scripts/agent.py'
sys.path.insert(0,str(AGENT.parent))
import agent

CLAUSE = 'ensures (on_err , unchanged (balance))'
HIT = 'on_err:unchanged:balance'
OFFER = 'invoice_import::ledger::exact'
SUBSTITUTION = f'''
[[workspace.metadata.core.replacements]]
from="invoice_import::ledger::due"
to="{OFFER}"
propagate=false
'''


def binding(tests, mode):
    names = {p.relative_to(tests).as_posix():sha(p.read_bytes()) for p in tests.rglob('*.rs')}
    tree = ''.join(f'{names[k]}  {k}\n' for k in sorted(names))
    return f'''
[[workspace.metadata.core.l2_bindings]]
symbol="{DEB}"
entry="debit_invoice"
package="invoice-import"
target="core_verify"
tests_sha256="{sha(tree.encode())}"
mode="{mode}"
protocol={2 if mode=='invariant' else 1}
clauses=["{CLAUSE}"]
'''


def diagnostic(doc):
    ds=[d for d in doc['diagnostics'] if d.get('code')=='ALLOC']
    assert len(ds)==1 and ds[0]['symbol']==DEB
    return ds[0]


def check(x, *opts):
    code,b=x.call('check',*opts,flags=[*FLAGS,'--stats','--preview-stats'])
    assert code==b['strict_exit_code']==1 and b['status']=='REJECT', (code,b['status'])
    assert b['roots'][QUO]['evidence']=='trusted_boundary'
    return b,diagnostic(b)


def proof(d,mode):
    assert d['operations_status']=='complete'
    [op]=d['available_operations']
    assert op['symbol']==OFFER and op['call_path']=='crate::ledger::exact'
    assert op['arguments']==['amount'] and op['behavior']=='BOUNDED_PASS'
    z=op['verification']
    assert z['mode']==mode and z['reference_checked'] is (mode=='reference')
    want = {'ops':[{'symbol':DEB,'args':[[0,1,2,4,4294967295]]}],'protocol':1}
    if mode=='invariant':
        want.update(protocol=2,invariant=dict(reset=dict(balance=3),rules=[]))
    assert z['domain']==want and z['scope']=='generated_sequences'
    assert z['attempts']==411 and z['clause_hits']=={HIT if mode=='invariant' else CLAUSE:978}
    return z


def four_way(x,mode,regular):
    barrier=attach(x)
    plain,disabled=check(x,'--no-suggestions')
    assert disabled['operations_status']=='disabled' and not disabled['available_operations']
    assert not plain['preview_cache'] and plain['cache']['advice']['adapter_builds']==0
    assert not (x.home/'.core-s-material-v1').exists()
    warm,d=check(x)
    assert warm['preview_cache'][0]['source']=='built',warm['preview_cache']
    z=proof(d,mode)
    assert warm['roots']==plain['roots']
    calibrate(x.work)
    cold=observe(x,regular,barrier,False)
    hot=observe(x,regular,barrier,True)
    # A foreign journal must remain untouched. Its contents cannot be reused.
    marker=x.home/'.core-s-pins-v1/pending'
    with marker.open('xb') as f:
        f.write(b'unowned')
    try:
        fault=observe(x,regular,barrier,True,fault=True)
        assert marker.read_bytes()==b'unowned'
    finally:
        marker.unlink()
    assert cold==hot==fault==(warm['diagnostics'],warm['roots'],warm['status'])
    x.record('public-four-way',mode=mode,bindings=1,states=['disabled','cold','hit','unavailable'],
             proof=z,writes=0,watchers=['app','regular','materials','pins'])
    return z


def public(x, mode, z):
    cfg=x.work/'acl.json'
    acl=dict(symbols=[DEB,OFFER],bindings=['amount'],paths=['crate::ledger::exact'],
             terminals=[],numeric_actions=False,boundaries=[])
    env=x.env|dict(CORE_PUBLIC_POLICY=str(cfg),CORE_AGENT_SCHEMA='core.agent.v3')
    def call():
        cfg.write_text(json.dumps(acl))
        p=x.run(sys.executable,'-I',AGENT,'check',env=env,check=False)
        obj=json.loads(p.stdout)
        assert p.returncode==1 and obj['schema']=='core.public.v3', (p.returncode, obj.get('code'))
        assert not any(t in p.stdout for t in [b'private_',b'pricing',b'warning',b'cache',b'snapshot',
                       b'clause_hits',b'attempts',b'elapsed',b'src/',b'boundary',b'preview_cache'])
        return p.stdout,diagnostic(obj)['available_operations'][0]['verification']
    _,redacted=call()
    assert redacted==dict(mode=mode,scope=z['scope'],protocol=z['domain']['protocol'],
                          reference_checked=z['reference_checked'])
    acl.update(numeric_actions=True,preview_evidence={DEB:dict(domain=z['domain'],clauses=list(z['clause_hits']))})
    original,published=call()
    assert published==dict(redacted,domain=z['domain'],hit_clauses=sorted(z['clause_hits']))
    hidden=x.app/'src/report.rs'
    old=hidden.read_bytes()
    manifest=x.manifest.read_bytes()
    for tag,count in [('private_first',1),('private_last',7)]:
        hidden.write_bytes(old+b''.join(f'\nfn {tag}_{n}() {{}}\n'.encode() for n in range(count)))
        x.manifest.write_bytes(manifest.replace(b'pricing.rate.v1',tag.encode()))
        x.install(x.grants())
        assert call()[0]==original
    hidden.write_bytes(old)
    x.manifest.write_bytes(manifest)
    x.install(x.grants())
    rc,doc=x.call('check')
    assert rc==1
    rules=agent.policy(cfg,True)
    assert agent.public_v3(doc,rules,rc)==json.loads(original)
    for key,value in [('mode','unrecognized'),('reference_checked',not z['reference_checked']),
                      ('domain',dict(z['domain'],path='private_path')),('new_field',True),('clause_hits',{})]:
        forged=copy.deepcopy(doc)
        diagnostic(forged)['available_operations'][0]['verification'][key]=value
        try:
            agent.public_v3(forged,rules,rc)
        except (ValueError,KeyError):
            continue
        raise AssertionError(key)
    x.record('public-projection',mode=mode,digest=sha(original),mutations=2,refused=5)


def negative(x,mode,src,broken,decl):
    # A valid static replacement cannot rescue a write before an error.
    src.write_text(broken.replace('return Err(1);','balance.cents = 0; return Err(1);'),newline='\n')
    bad,d=check(x)
    assert d['operations_status']=='complete' and d['available_operations']==[]
    assert bad['cache']['advice']['counterexamples']==1
    assert not list((x.work/'regular').rglob('counterexamples'))
    src.write_text(broken,newline='\n')
    # The process writes a v1 header even though it was launched for v2.
    if mode=='invariant':
        entry=x.app/'tests/core_verify.rs'
        original=entry.read_bytes()
        entry.write_text('fn main(){println!(r#"{{"protocol":1,"ops":[]}}"#);}\n',newline='\n')
        x.manifest.write_text(x.original+SUBSTITUTION+binding(x.app/'tests',mode),newline='\n')
        reject,mismatched=check(x)
        assert mismatched['operations_error']=='ADAPTER_MODE' and not mismatched['available_operations']
        assert reject['cache']['advice']['adapter_builds']==1
        entry.write_bytes(original)
    other='invariant' if mode=='reference' else 'reference'
    x.manifest.write_text(x.original+SUBSTITUTION+binding(x.app/'tests',other),newline='\n')
    wrong,d=check(x)
    assert d['operations_status']=='incomplete' and not d['available_operations']
    assert d['operations_error']=='ADAPTER_TRUNCATED' and wrong['cache']['advice']['adapter_builds']==1
    if mode=='invariant':
        x.manifest.write_text(x.original+SUBSTITUTION,newline='\n')
        no,d=check(x)
        assert d['operations_error']=='ADAPTER_TRUNCATED' and not d['available_operations']
        assert no['cache']['advice']['adapter_builds']==1
    x.manifest.write_text(decl,newline='\n')
    x.record('excluded',mode=mode,counterexamples=1,wrong_mode='rejected',fallbacks=0,
             wrong_header=(mode=='invariant'))


def revocation(x,mode,src,applied,decl):
    src.write_text(applied,newline='\n')
    args=['--mode','invariant'] if mode=='invariant' else []
    common=['verify',DEB,'--seed','7']
    rc,ok=x.call(*common,*args)
    assert rc==0 and ok['status']=='BOUNDED_PASS' and ok['roots'][DEB]['evidence']=='verified'
    assert ok['l2'].get('mode','reference')==mode
    rc,cond=x.call('verify',QUO,'--seed','7',*args)
    assert rc==2 and cond['l2']['status']=='NOT_RUN'
    rc,wrong=x.call(*common,*([] if args else ['--mode','invariant']))
    assert rc==2 and wrong['l2']['reason']=='L2_BINDING_MODE'
    def stale():
        for cmd in ['query','impact']:
            rc,d=x.call(cmd,DEB,'--snapshot',ok['snapshot'])
            assert rc==2 and d['status']=='STALE' and not d.get('result')
    for old,new,why in [('protocol=2' if args else 'protocol=1','protocol=9','L2_BINDING_PROTOCOL'),
                        ('debit_invoice','other_entry','L2_BINDING_DECLARATION'),
                        (CLAUSE,'other_clause','L2_BINDING_DECLARATION'),
                        ('target="core_verify"','target="unknown"','L2_BINDING')]:
        assert decl.count(old)==1
        x.manifest.write_text(decl.replace(old,new),newline='\n')
        stale()
        rc,d=x.call('check')
        assert rc==2 and why in [v['reason'] for v in d['diagnostics']],why
    x.manifest.write_text(x.original+SUBSTITUTION,newline='\n')
    stale()
    x.manifest.write_text(decl,newline='\n')
    path=x.app/'tests/core_verify.rs'
    data=path.read_bytes()
    path.write_bytes(data+b'\n// different adapter revision\n')
    stale()
    rc,d=x.call('check')
    assert rc==2 and 'L2_BINDING_IDENTITY' in [v['reason'] for v in d['diagnostics']]
    x.manifest.write_text(x.original+SUBSTITUTION+binding(x.app/'tests',mode),newline='\n')
    stale()
    path.write_bytes(data)
    x.manifest.write_text(decl,newline='\n')
    assert x.call('query',DEB,'--snapshot',ok['snapshot'])[0]==0
    # The explicit binding is also part of reference (v1) record identity.
    src.write_text(applied.replace('return Err(1);','balance.cents = 0; return Err(1);'),newline='\n')
    rc,failure=x.call(*common,*args)
    assert rc==1 and failure['status']=='COUNTEREXAMPLE'
    ce=failure['l2']['ce_id']
    src.write_text(applied,newline='\n')
    x.manifest.write_text(x.original+SUBSTITUTION,newline='\n')
    rc,gone=x.call('replay',ce)
    assert rc==2 and gone['l2']['reason']=='REPLAY_BINDING_CHANGED'
    x.manifest.write_text(decl,newline='\n')
    rc,back=x.call('replay',ce)
    assert rc==0 and back['l2']['ce_id']==ce and back['l2']['reproduced'] is False
    x.record('identity',mode=mode,stale=14,restored=True,conditional='NOT_RUN',
             revoked=gone['l2']['reason'],restored_replay=back['status'])


def without_adapter(x,src,broken):
    src.write_text(broken,newline='\n')
    (x.app/'tests').rename(x.work/'detached')
    manifest=x.original.replace('[[test]]\nname = "core_verify"\nharness = false\n','')
    assert manifest!=x.original
    x.manifest.write_text(manifest+SUBSTITUTION,newline='\n')
    doc,d=check(x)
    [op]=d['available_operations']
    assert op['behavior']=='UNVERIFIED' and 'verification' not in op
    assert doc['cache']['advice']['adapter_builds']==0
    x.record('no-adapter',behavior=op['behavior'],builds=0)


def run(x,mode):
    regular=x.work/'regular'
    x.env['CARGO_TARGET_DIR']=str(regular)
    x.env.pop('CARGO_PROFILE_DEV_DEBUG',None)
    x.install(x.grants())
    tests=x.app/'tests'
    if mode=='invariant':
        shutil.copyfile(HERE/'adapters/invoice-import.rs',tests/'core_verify.rs')
        (tests/'runtime').mkdir()
        shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs',tests/'runtime/adapter.rs')
    src=x.app/'src/ledger.rs'
    broken=src.read_text().replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}')
    broken+='\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn exact(amount:u32)->u32{amount}\n'
    decl=x.original+SUBSTITUTION+binding(tests,mode)
    x.manifest.write_text(decl,newline='\n')
    src.write_text(broken,newline='\n')
    z=four_way(x,mode,regular)
    public(x,mode,z)
    negative(x,mode,src,broken,decl)
    revocation(x,mode,src,broken.replace('let charge = due(amount);','let charge = crate::ledger::exact(amount);'),decl)
    if mode=='reference':
        without_adapter(x,src,broken)


if __name__=='__main__':
    work,cli=map(Path,sys.argv[1:3])
    work.mkdir(mode=0o700)
    for mode in ['invariant','reference']:
        run(Lab(work/mode,cli),mode)
