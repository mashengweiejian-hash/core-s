from common import *
from views import Lab,FLAGS,QUO
from breakdown import summarize
from statistics import median
import preview_binding as bind
def disk(p):
    return sum(f.stat().st_size for f in p.rglob('*') if f.is_file() and not f.is_symlink())
def batch(n):
    x=Lab(LAB/('timing'+str(n)),NEW)
    x.install(x.grants())
    x.env.pop('CARGO_PROFILE_DEV_DEBUG',None)
    clock=x.work/('timer.exe' if os.name=='nt' else 'timer')
    subprocess.run(['rustc','--edition','2021',ROOT/'scripts/v04/m3/observe.rs','-o',clock],check=True)
    log=x.work/'units'
    # cargo core replaces CARGO before invoking its subcommand. Reattach the
    # external observer there, retaining the real cargo core dispatch overhead.
    wrapper=x.work/'dispatch'
    wrapper.mkdir(mode=0o700)
    subprocess.run(['rustc','--edition','2021',HERE.parent/'scripts/v04/g5_dispatch.rs','-o',wrapper/BIN],check=True)
    x.env.update(G5_TIMER=str(clock),G5_REAL_CLI=str(x.cli),PHASE_FILE=str(log),
                 REAL_CARGO=str(Path(shutil.which('cargo')).absolute()),
                 PATH=str(wrapper)+os.pathsep+x.env['PATH'])
    assert Path(shutil.which('cargo-core',path=x.env['PATH'])).samefile(wrapper/BIN)
    ledger=x.app/'src/ledger.rs'
    names=['exact','charge'][:n]
    ns='invoice_import::ledger::'
    text=ledger.read_text().replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}')
    ledger.write_text(text+''.join(f'\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn {k}(amount:u32)->u32{{amount}}\n' for k in names),newline='\n')
    x.manifest.write_text(x.original+''.join(bind.SUBSTITUTION.replace('::exact','::'+k) for k in names)+bind.binding(x.app/'tests','reference'),newline='\n')
    times={'B':[],'C':[]}
    canonical=None
    for j in range(-1,9):
        for key in ('BC' if (j+n)%2==0 else 'CB'):
            args=['cargo','core','check','--json','--stats','--preview-stats',*FLAGS]+(['--preview-cache','off'] if key=='B' else [])
            t=time.monotonic_ns()
            p=subprocess.run(args,cwd=x.app,env=x.env,capture_output=True,timeout=300)
            ms=(time.monotonic_ns()-t)/1e6
            row=dict(n=n,j=j,side=key,ms=ms,sha=sha(p.stdout),rc=p.returncode,args=args)
            with (OUT/'mixed-times.jsonl').open('ab') as f:f.write(encode(row)+b'\n')
            d=json.loads(p.stdout)
            phases=summarize(log)
            ops=[op for e in d['diagnostics'] for op in e.get('available_operations',[])]
            assert p.returncode==1 and d['status']=='REJECT' and d['roots'][QUO]['evidence']=='trusted_boundary'
            assert {op['symbol'] for op in ops}=={ns+k for k in names} and len(ops)==n
            assert d['cache']['advice']['adapter_builds']==n and all(o['behavior']=='BOUNDED_PASS' and o['verification']['reference_checked'] for o in ops)
            if canonical is None:canonical=ops
            assert ops==canonical
            rows=d['preview_cache']
            assert len(rows)==n and [v['phase'] for v in phases]==['check','test']*n
            for v in phases:
                assert {'invoice_import','exchange_quote'}<=set(v['built'])
                if v['phase']=='test':assert 'core_verify' in v['built']
                if j>=0 and key=='C':
                    assert {'serde','serde_core','serde_json','core_spec','core_contracts'}<=set(v['fresh'])
                    assert not {'invoice_import','exchange_quote','core_verify'}.intersection(v['fresh'])
            if key=='B':assert all(s['source']=='disabled' and not s['fresh'] for s in rows)
            elif j>=0:assert all(s['source']=='hit' and s['fresh']>=6 for s in rows)
            assert not list(x.app.parent.glob('.core-preview-*'))
            save(OUT/'timings'/f'{n}-{j}-{key}.json',row|dict(units=phases,detail=rows,ops=ops,bytes=disk(x.work),residue=0))
            if j>=0:times[key].append(ms)
    b,c=map(median,times.values())
    save(OUT/f'mixed-{n}.json',dict(raw=times,b=b,c=c,drop=1-c/b,delta=[v-u for u,v in zip(*times.values())]))
    assert c<=.70*b
if __name__=='__main__':
    for number in [1,2]:batch(number)
