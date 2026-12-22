"""Public smoke only. Exercise the actual G5 checks without starting a formal batch."""
import hashlib
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

import bench
from freeze import BASE, read

ROOT = bench.ROOT
sys.path.insert(0,str(ROOT/'scripts/v04/m3'))
from views import Lab, FLAGS, QUO
from breakdown import summarize
import preview_binding as bind

PRODUCT = '6dd99b9fbe7bb56e63f14ad310e79f55ed46533f'
TARGETS = {'darwin':'aarch64-apple-darwin', 'win32':'x86_64-pc-windows-msvc',
           'linux':'x86_64-unknown-linux-gnu'}
LAB, OUT = (Path(p).resolve() for p in sys.argv[1:])
BIN = 'cargo-core'+bench.EXE
NEW = LAB/'new/bin'/BIN
OLD = LAB/'old/bin'/BIN


def save(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open('xb') as f:
        f.write(encode(value)+b'\n')


def encode(data):
    return json.dumps(data,sort_keys=True,allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def identity():
    assert read('git','rev-parse',PRODUCT+'^{tree}') == '8f2b35f07440ad5a84938bc7c2f32ee6b22c619d'
    assert read('git','rev-parse','v0.3.0^{commit}') == BASE
    assert read('git','rev-parse',BASE+'^{tree}') == '25e35edca7af6f22b539dd544de48934804758de'
    assert read('git','rev-parse','--is-shallow-repository') == 'false'
    changed = read('git','diff','--name-only',PRODUCT,'HEAD').splitlines()
    assert changed == ['.github/workflows/ci.yml','.github/workflows/g5-quick.yml',
                       'scripts/v04/bench.py','scripts/v04/g5_dispatch.rs','scripts/v04/g5_quick.py']
    assert bench.sha(Path(bench.__file__)) == '2bd9e49ed917c2c7111d04d90af578d5abec281ae9c2cea2ab2fe58fb2693314'
    assert not read('git','status','--porcelain')
    return dict(commit=read('git','rev-parse','HEAD'),product=PRODUCT,baseline=BASE,
                target=TARGETS[sys.platform],cli={'B':bench.sha(OLD),'C':bench.sha(NEW)},
                driver=bench.sha(Path(__file__)),public_only=True)


def record_scene(name, times, ok):
    b,c=map(median,times.values())
    result=dict(scene=name,raw=times,b=b,c=c,drop=1-c/b,ok=ok)
    save(OUT/'scenes'/(name+'.json'),result)
    print(name,round(b,2),round(c,2),round(100*(1-c/b),1),ok,flush=True)
    return result


def regular(check):
    work=LAB/'regular'
    prepare,sample,verify_pins=bench.session(work,OLD.parent,NEW.parent)
    info=json.loads((work/'report/host.json').read_bytes())
    assert info['cli']==check['cli'] and info['host']['target']==check['target']
    assert info['sdk_sha256']=='8f36552a82880bbc906e179da15789ebfae13d186d504338a40f914a9a723916'
    save(OUT/'host.json',info)
    results=[]
    scenes=[(mode,scene) for mode in ('cold','native','hot') for scene in bench.SCENES]+[('hot2','pass')]
    for group,(mode,scene) in enumerate(scenes):
        times={'B':[],'C':[]}
        hot=mode.startswith('hot')
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            if hot:
                cwd=prepare(Path(tmp),scene)
                for side in ('CB' if mode=='hot2' else 'BC'):
                    sample(cwd,group,scene,mode,side,-1,True)
            for j in range(3 if hot else 2):
                with tempfile.TemporaryDirectory(dir=tmp) as pair:
                    if not hot:
                        cwd=prepare(Path(pair),scene)
                    for side in ('CB' if (group+j+int(mode=='hot2'))%2 else 'BC'):
                        if mode=='native':
                            sample(cwd,group,scene,mode,side,j,True)
                        times[side].append(sample(cwd,group,scene,mode,side,j))
        b,c=map(median,times.values())
        if mode=='cold':
            ok=c<=1.20*b+250
        elif scene in ('one','two'):
            ok=c<=.60*b if mode=='native' else c<=.50*b and c<=(2000 if scene=='one' else 3200)
        else:
            ok=c<=1.20*b+100
        results.append(record_scene(mode+'-'+scene,times,ok))
        verify_pins()
    return results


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
    subprocess.run(['rustc','--edition','2021',ROOT/'scripts/v04/g5_dispatch.rs','-o',wrapper/BIN],check=True)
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
    for j in range(-1,3):
        for key in ('BC' if (j+n)%2==0 else 'CB'):
            args=['cargo','core','check','--json','--stats','--preview-stats',*FLAGS]+(['--preview-cache','off'] if key=='B' else [])
            t=time.monotonic_ns()
            p=subprocess.run(args,cwd=x.app,env=x.env,capture_output=True,timeout=300)
            ms=(time.monotonic_ns()-t)/1e6
            row=dict(n=n,j=j,side=key,ms=ms,sha=sha(p.stdout),rc=p.returncode,args=args)
            with (OUT/'mixed-times.jsonl').open('ab') as f:f.write(encode(row)+b'\n')
            d=json.loads(p.stdout)
            ops=[op for e in d['diagnostics'] for op in e.get('available_operations',[])]
            save(OUT/'receipts'/f'{n}-{j}-{key}.json',row|dict(
                units_seen=log.is_file(), reject=d.get('status')=='REJECT', candidates=len(ops),
                builds=(d.get('cache') or {}).get('advice',{}).get('adapter_builds')))
            phases=summarize(log)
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
    return record_scene('mixed-'+str(n),times,c<=.70*b)


def main():
    assert __debug__ and os.environ['CARGO_NET_OFFLINE']=='true'
    assert sys.platform!='darwin' or os.environ.get('MAC_DEV_QUEUE')=='1'
    assert not OUT.exists()
    OUT.mkdir(mode=0o700)
    os.environ['PATH']=str(NEW.parent)+os.pathsep+os.environ['PATH']
    assert Path(shutil.which('cargo-core')).samefile(NEW)
    check=identity()
    save(OUT/'identity.json',check)
    try:
        results=regular(check)
        for n in (1,2):
            results.append(batch(n))
            assert identity()==check
        assert len(results)==15 and sum(len(r['raw']['C']) for r in results)==37
        risk=[r['scene'] for r in results if not r['ok'] and r['scene'] not in ('hot-pass','hot2-pass')]
        if not any(r['ok'] for r in results if r['scene'] in ('hot-pass','hot2-pass')):
            risk.append('successive-pass')
        save(OUT/'result.json',dict(public_pairs=37,formal_pairs=0,risk=risk))
        print('PRECHECK',risk or 'OK',flush=True)
    finally:
        # Preserve stage receipts and call counts, never the workspaces or raw CLI output.
        for name in ('diagnostics.jsonl','pairs.jsonl'):
            log=LAB/'regular/report'/name
            if log.is_file():
                with (OUT/name).open('xb') as f:
                    for line in log.read_bytes().splitlines():
                        data=json.loads(line)
                        for field in ('executed','reused'):
                            if field in data:
                                data[field]=len(data[field])
                        f.write(encode(data)+b'\n')


if __name__=='__main__':
    main()
