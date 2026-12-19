"""Development probes for conditional evidence and bound previews."""
from pairs import *
from lab import set_owner, encode
import os,time
QUO='invoice_import::pricing::quote'
DEB='invoice_import::ledger::debit'

def waiver(x,snap,extra=None,expiry=1893456000):
    data=json.loads(x.policy.read_bytes())
    data['advisory']=dict(rules='v0.4',snapshot=snap,expires=expiry,
                          roots={QUO:'approved_condition'}|(extra or {}))
    x.policy.chmod(0o600)
    x.policy.unlink()
    x.policy.write_bytes(encode(data))
    if os.name=='nt': set_owner(x.policy)
    x.policy.chmod(0o400)

def check(x,*args):
    code,b=x.call('check',*args,flags=[*FLAGS,'--stats'])
    assert b['effective_exit_code']==code
    print(args,b['status'],code,b.get('suggestions'),b.get('cache',{}).get('advice'),
          [(d.get('code'),d.get('reason')) for d in b['diagnostics'] if d.get('severity')!='warning'][:3],flush=True)
    return b

def preview(x):
    ledger=x.app/'src/ledger.rs'
    raw=ledger.read_text()
    body=raw.replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}')
    assert body!=raw
    for n in (1,2):
        names=['exact','charge'][:n]
        ns='invoice_import::ledger::'
        code=body+''.join(f'\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn {k}(amount:u32)->u32{{amount}}\n' for k in names)
        ledger.write_text(code,newline='\n')
        x.manifest.write_text(x.original+''.join(f'\n[[workspace.metadata.core.replacements]]\nfrom="{ns}due"\nto="{ns}{k}"\npropagate=false\n' for k in names),newline='\n')
        x.env.pop('CARGO_PROFILE_DEV_DEBUG',None)
        for kind in ['warmup','off','on']:
            flags=['--preview-stats']+(['--preview-cache','off'] if kind=='off' else [])
            start=time.monotonic()
            b=check(x,*flags)
            elapsed=time.monotonic()-start
            cost=b['cache']['advice']
            rows=b['preview_cache']
            found=[op for d in b['diagnostics'] for op in d.get('available_operations',[])]
            x.record(f'preview-{n}-{kind}',cost=cost,rows=rows,elapsed=elapsed,ops=found)
            assert b['status']=='REJECT' and b['roots'][QUO]['evidence']=='trusted_boundary'
            assert {op['symbol'] for op in found}=={ns+k for k in names} and len(found)==n
            assert cost['adapter_builds']==n and all(op['behavior']=='BOUNDED_PASS' for op in found)
            if kind=='off':assert all(r['source']=='disabled' and r['fresh']==0 for r in rows)
            if kind=='on':assert all(r['source']=='hit' and r['fresh']>=6 for r in rows)
        ledger.write_text(code.replace('{amount}','{amount - amount}'),newline='\n')
        b=check(x,'--preview-stats')
        assert b['cache']['advice']['counterexamples']==n and not any(d.get('available_operations') for d in b['diagnostics'])
    ledger.write_text(raw,newline='\n')
    x.manifest.write_text(x.original,newline='\n')

def soft(x):
    plain=check(x)
    assert not plain['waived'] and plain['strict_exit_code']==2 and plain['status']=='CONDITIONAL'
    waiver(x,plain['snapshot'])
    b=check(x,'--advisory')
    assert b['strict_exit_code']==2 and b['effective_exit_code']==0 and b['waived'] and b['status']=='CONDITIONAL'
    strict=check(x)
    assert strict['effective_exit_code']==2 and strict['snapshot']==plain['snapshot']
    assert not b['cache']['published'] and not strict['cache']['reused']
    assert x.call('check','--advisory',flags=[])[0]==3
    assert x.call('check','--advisory',flags=['--rules','v0.4','--schema','core.agent.v2'])[0]==3
    x.record('strict-cache',status=b['status'],strict=2,effective=0,restored=2)
    opaque=x.app/'src/report.rs'
    text=opaque.read_bytes()
    opaque.write_bytes(text+b'\nfn missing_inventory(){fn local(){}}\n')
    blocked=check(x,'--advisory')
    assert not blocked['coverage']['complete'] and blocked['effective_exit_code']==2
    opaque.write_bytes(text)
    assert x.call('check','--advisory','--snapshot','s_'+'a'*64)[0]==2
    x.record('incomplete-and-stale')
    for cmd in [['verify',DEB,'--seed','7'],['replay','ce_invalid'],['query',DEB],['impact',DEB]]:
        assert x.call(*cmd,'--advisory',flags=[*FLAGS,'--stats'])[0]==3
    waiver(x,plain['snapshot'],expiry=1)
    assert check(x,'--advisory')['effective_exit_code']==2
    waiver(x,plain['snapshot'])
    source=x.app/'src/ledger.rs'
    old=source.read_text()
    ident='invoice_import::ledger::extra'
    for form,expected in [('12u32 << 1u32',0),('rates::levy(1)',2),('1u32 / 0u32',1),('missing',1)]:
        source.write_text(old+'\n#[core_contracts::contract(no_alloc,no_panic)] pub fn extra()->u32{'+form+'}\n',newline='\n')
        a=check(x,'--advisory')
        assert a['effective_exit_code']!=0
        waiver(x,a['snapshot'],{ident:'literal_shift'})
        w=check(x,'--advisory')
        assert w['effective_exit_code']==expected and w['strict_exit_code']==a['effective_exit_code']
        assert w['waived']==(expected==0)
        x.record('syntax-'+str(expected),strict=w['strict_exit_code'],effective=expected,waived=w['waived'])
    source.write_text(old,newline='\n')
    x.install({})
    b=check(x)
    waiver(x,b['snapshot'])
    assert check(x,'--advisory')['effective_exit_code']==2
    x.install(x.grants())
    baseline=x.grants()
    for entry in baseline.values():entry['expires']=1
    x.install(baseline)
    assert check(x,'--advisory')['effective_exit_code']==2
    x.install(x.grants(),build={})
    assert check(x,'--advisory')['effective_exit_code']==2
    x.install(x.grants())
    x.record('strict-soft')

if __name__=='__main__':
    x=Lab(Path(sys.argv[1]),Path(sys.argv[2]))
    x.install(x.grants())
    if 'preview' not in sys.argv[3:]: soft(x)
    if 'soft' not in sys.argv[3:]: preview(x)
