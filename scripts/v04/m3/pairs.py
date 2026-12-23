"""Developer comparisons. Only isolated copies are ever mutated."""
from parity import costs, observations
import json, shutil, sys, subprocess
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'mixed'))
from lab import ROOT,Lab,sha,FLAGS

def metrics(blob):
    fmt=subprocess.run(['rustfmt','--edition','2021','--config','skip_children=true'],input=blob,stdout=subprocess.PIPE,check=True).stdout
    return dict(lines=sum(bool(l.strip()) and not l.strip().startswith(b'//') for l in fmt.splitlines()),bytes=len(fmt),sha256=sha(fmt))

def prepare(x,project):
    if project!='invoice-import':
        x.app=x.work/'repo/examples'/project
        shutil.copytree(ROOT/'examples'/project,x.app,ignore=shutil.ignore_patterns('target'))
        if project=='credit':
            # Inventory v3 is library-only. Both measurements use exactly the same two
            # unchanged libraries. The terminal UI remains in the legacy e2e matrix.
            m=x.app/'Cargo.toml'
            m.write_text(m.read_text().replace(',"statement"',''),newline='\n')
            x.run('cargo','generate-lockfile','--offline')
    return x.app/'wallet' if project=='credit' else x.app

def run(x,project):
    lib=prepare(x,project)
    adapter=lib/'tests/core_verify.rs'
    src=lib/('src/ledger.rs' if project=='invoice-import' else 'src/lib.rs')
    data=src.read_text()
    ref=adapter.read_bytes()
    thin=(HERE/'adapters'/f'{project}.rs').read_bytes()
    runtime=ROOT/'crates/core-verify/src/adapter.rs'
    rates={k:metrics(v) for k,v in [('reference',ref),('invariant',thin)]}
    assert 4*rates['invariant']['lines']<=3*rates['reference']['lines'],rates
    symbol,needle,write,other={
        'starter':('meter::spend','return Err(1);','meter.remaining = 0; return Err(1);','return Err(9);'),
        'credit':('wallet::post','account.revision = expected;\n            Err(e)','Err(e)','account.revision = expected;\n            Err(9)'),
        'invoice-import':('invoice_import::ledger::debit','return Err(1);','balance.cents = 0; return Err(1);','return Err(9);')
    }[project]
    assert data.count(needle)==1
    costs(project,lib,src,symbol,rates)
    observed=[]
    domains=[]
    for light in [False,True]:
        mode='invariant' if light else 'reference'
        if light:
            adapter.write_bytes(thin)
            (lib/'tests/runtime').mkdir()
            shutil.copy(runtime,lib/'tests/runtime/adapter.rs')
        args=['verify',symbol,'--seed','7']+(['--mode','invariant'] if light else [])
        def expect(command,code,status):
            actual,b=x.call(*command)
            z=b.get('l2',{})
            brief=(project,mode,command[0],actual,b['status'],z.get('reason'),[d.get('reason') for d in b.get('diagnostics',[])][:3])
            print(*brief,flush=True)
            assert (actual,b['status'])==(code,status),brief
            assert b['roots'][symbol]['evidence']=='verified'
            if light: assert z['reference_checked'] is False and z['mode']=='invariant'
            return z
        for fault,mutation in [('atomic',write),('return',other)]:
            src.write_text(data.replace(needle,mutation),newline='\n')
            if fault=='return' and light:
                z=expect(args,0,'BOUNDED_PASS')
                assert all('unchanged' in k for k in z['ids'])
                continue
            z=expect(args,1,'COUNTEREXAMPLE')
            ce=z['counterexample']
            assert ce['schema']==('core.ce.v2' if light else 'core.ce.v1')
            assert ce['shrink']['confirmed'] and ce['shrink']['shortlex_minimum']
            minimal=ce['minimal']
            cause=minimal['failure']['root']
            assert ('unchanged' in cause['rule'])==(fault=='atomic')
            if fault=='atomic':
                domains.append(ce['domain']['ops'])
                if not light: sample=minimal
                else:
                    assert sample['sequence']==minimal['sequence']
                    for a,b in zip(sample['trace'],minimal['trace'],strict=True):
                        assert all(a[k]==b[k] for k in ['before','after','op']) and a['actual']['code']==b['actual']['code']
            cmd=['replay',z['ce_id']]
            repeated=expect(cmd,1,'COUNTEREXAMPLE')
            assert repeated['reproduced'] and repeated['ce_id']==z['ce_id'] and repeated['sequence']==minimal['sequence']
            x.record(project+'-'+mode+'-'+fault,id=z['ce_id'],cause=cause,steps=len(minimal['sequence']),shrink=ce['shrink'])
            src.write_text(data,newline='\n')
            fixed=expect(cmd,0,'BOUNDED_PASS')
            assert not fixed['reproduced'] and fixed['ce_id']==z['ce_id']
            if light:
                adapter.write_bytes(thin+b'\n// observer revision\n')
                assert x.call(*cmd)[1]['l2']['reason']=='REPLAY_BINDING_CHANGED'
                adapter.write_bytes(thin)
        src.write_text(data,newline='\n')
        full=expect(args,0,'BOUNDED_PASS')
        observed.append(observations(x,lib,light,domains[-1]))
        assert full['attempts']==observed[-1]['sequences']
        if light:
            assert x.call(*args[:-2])[0]!=0
            if project=='invoice-import':
                assert x.call('verify','invoice_import::pricing::quote','--mode','invariant','--seed','1')[1]['l2']['status']=='NOT_RUN'
    assert domains[0]==domains[1] and observed[0]==observed[1]
    x.record(project,observations=observed[0],domain=sha(json.dumps(domains[0]).encode()),**rates)
    return rates

if __name__=='__main__':
    x=Lab(Path(sys.argv[1]),Path(sys.argv[2]))
    x.install(x.grants())
    result=[run(x,n) for n in ('invoice-import','starter','credit')]
    totals=[sum(row[k]['lines'] for row in result) for k in ('reference','invariant')]
    assert 5*totals[1]<=3*totals[0]
    x.record('comparison',lines=totals,shared=metrics((ROOT/'crates/core-verify/src/adapter.rs').read_bytes()),rustfmt=x.run('rustfmt','--version').stdout.decode().strip())
