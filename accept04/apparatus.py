"""Frozen pair runner. All checks run on the installed binary. No generated input exists before the barrier."""
from common import *
import tempfile
from lab import Lab,FLAGS,DEBIT,QUOTE,V,T
from views import waiver
from check_m2a import SAFE
from e2e import Trial
import check_native as native, dist, install
from validate import Site
from pairs import prepare
import preview_binding as pb
from accept import complete
from design import LAYOUT
from itertools import product
from unittest.mock import patch

case={}
ledger=OUT/'ledger.jsonl'
ids=[]
def seal(obj):
    buf=encode(obj)
    name=sha(buf)
    path=OUT/'raw'/(name+'.json')
    if not path.is_file():save(path,obj)
    assert sha(path.read_bytes().rstrip())==name
    return name

def audit(k,**v):
    data=dict(cmd=k,**v)
    key=seal(data)
    r=dict(id=case['id'],row=key)
    with (OUT/'observations.jsonl').open('ab') as f:f.write(encode(r)+b'\n')
    ids.append(key)

def basic(x,*cmd,flags=FLAGS,rc=None):
    p=x.run(x.cli,*cmd,'--json',*flags,check=False)
    b=json.loads(p.stdout)
    # No raw private diagnostic strings or local paths in the exported ledger.
    names={s:sha(s.encode()) for s in b.get('roots',{})}
    audit(['cargo-core',*cmd,'--json',*flags],rc=p.returncode,status=b['status'],strict=b.get('strict_exit_code'),
          raw=sha(p.stdout),snapshot=b.get('snapshot'),coverage=b.get('coverage'),
          roots={names[s]:[a['evidence'],[sha(z['id'].encode()) for z in a.get('boundaries',[])]] for s,a in b.get('roots',{}).items()},
          issues=[[d.get('code'),d.get('line'),sha(encode(d.get('path')))] for d in b.get('diagnostics',[]) if d.get('severity')!='warning'],
          l2=b.get('l2',{}).get('status') if b.get('l2') else None,ce=(b.get('l2') or {}).get('ce_id'),cache=sha(encode(b.get('cache'))))
    if rc is not None:assert p.returncode==rc
    if flags==FLAGS:assert b['schema']=='core.agent.v3' and b['effective_exit_code']==p.returncode
    return b

def native_site(folder,i,f,q):
    t=Trial(folder,'starter','v0.4')
    t.src.write_text(t.original.replace('Err(1)',f'Err({q["n"]})'),newline='\n')
    root=folder/'target/core/v1'
    d=t.core('check')
    snap=d['snapshot']
    state,=root.glob('*/state.json')
    folder=root/'native'
    audit('cargo core check --rules v0.4 --json',input=digest(t.src),snap=snap,raw=sha(encode(d)),rc=0)
    if i==0 and f:
        outside=root/q['tag']
        outside.mkdir()
        path=folder/snap
        native.redirect(path,outside)
        try:
            d=t.core('check',rc=2)
            assert d['status']=='UNKNOWN' and not list(outside.iterdir())
        finally:native.unlink_redirect(path)
        return 'owner-refused'
    if i==1 and f:
        if os.name=='nt':native.windows_busy(t,state)
        else:
            path=folder/snap
            path.mkdir()
            w=path/'env'
            with w.open('xb') as handle:
                handle.write(q['tag'].encode())
                handle.flush()
                assert t.core('check',rc=2)['status']=='UNKNOWN' and w.read_bytes()==q['tag'].encode()
        return 'protected'
    if i==2:
        stat=t.src.stat()
        old=t.src.read_bytes()
        new=old if not f else old.replace(b'Err(',b'Bad(')
        assert (new!=old)==f and len(new)==len(old)
        t.src.write_bytes(new)
        os.utime(t.src,ns=(stat.st_atime_ns,stat.st_mtime_ns))
        if f:
            d=t.core('check',rc=1)
            assert d['status']!='PASS' and not d.get('result')
            audit('cargo core check',rc=1,raw=sha(encode(d)),source=digest(t.src))
            return 'stale'
    if i==3 and f:
        native.killed_writer(t,state,folder)
        return 'interrupted'
    assert t.core('check')['snapshot']==snap
    return 'PASS'

def reuse(folder,i,f,q):
    x=Site(folder/'instrument',NEW.parent)
    x.set('one')
    x.lib.write_text(x.lib.read_text().replace('pay',q['tag']))
    ref,one,_=x.run('prime')
    assert [v['source'] for v in one]==['built']
    args=[]
    cleanup=None
    if f and i==0:
        for p in x.packs.iterdir():
            p.chmod(0o600)
            z=bytearray(p.read_bytes())
            z[q['n']]^=1
            p.write_bytes(z)
            p.chmod(0o400)
    if f and i==1:args=['--features','new']
    if i==2:
        if f:(x.pins/'pending').write_bytes(q['tag'].encode())
        else:
            from concurrent.futures import ThreadPoolExecutor
            second=x.root/'second'
            with ThreadPoolExecutor(max_workers=1) as pool:
                fut=pool.submit(subprocess.run,[x.cli,'check','--json','--preview-stats','--rules','v0.4','--schema','core.agent.v2'],cwd=x.work,env=x.env|dict(CARGO_TARGET_DIR=str(second)),capture_output=True,timeout=300)
                b,s,_=x.run('reader')
                p=fut.result()
            assert p.returncode==1 and json.loads(p.stdout)['preview_cache'][0]['source']=='hit' and b==ref and s[0]['source']=='hit'
    if f and i==3:
        outside=folder/q['tag']
        outside.mkdir()
        x.packs.rename(folder/'keep')
        native.redirect(x.packs,outside)
        cleanup=x.packs
    try:
        b,stats,units=x.run('challenge',*args)
        audit('check --preview-stats',args=args,trace=digest(x.rows),facts=stats,units=units,rc=1)
        assert b==ref and len(stats)==1
        if f and i==3:assert not list(outside.iterdir())
        if f and i==2:
            assert (x.pins/'pending').read_bytes()==q['tag'].encode()
            (x.pins/'pending').unlink()
            assert x.run('recovered')[1][0]['source']=='hit'
        return stats[0]['source']
    finally:
        if cleanup:native.unlink_redirect(cleanup)

def install_site(folder,i,f,q):
    bundle=LAB/'dist/bundle'
    lock=read(OUT/'receipt.json')
    pin=lock['sums']
    raw,files=install.verify(bundle,pin,dist.V)
    assert sha(raw)==lock['archive']
    dest=folder/('项目 '+q['tag'])
    install.apply(dest,bundle,pin,dist.V)
    assert digest(dest/BIN)==lock['installed']
    original=install.current(dest)
    clean={p.name:digest(p) for p in dest.iterdir()}
    other=folder/'second'
    other.mkdir()
    name=install.package(dist.V,install.target())
    files['THIRD-PARTY.txt']+=q['tag'].encode()
    if f and i==0:files['BUILD.json']=encode(json.loads(files['BUILD.json'])|{'target':'other-'+q['tag']})
    if f and i==2:files['../'+q['tag']]=files.pop('LICENSE-MIT')
    blob=dist.archive(files,os.name=='nt')
    (other/name).write_bytes(blob)
    sums=(sha(blob)+'  '+name+'\n'+lock['installed']+'  '+BIN+'\n').encode()
    (other/'SHA256SUMS').write_bytes(sums)
    if f and i==1:(other/name).write_bytes(blob[:-q['n']])
    if f and i==3:(folder/('.'+dest.name+'.lock')).mkdir()
    def attempt():install.apply(dest,other,sha(sums),dist.V,True)
    audit('install --upgrade',archive=digest(other/name),pin=sha(sums),binary=lock['installed'])
    if f:
        from negative import refuse
        with patch.object(install.subprocess,'run',side_effect=AssertionError('execution before validation')):refuse(attempt)
        assert not (folder/q['tag']).exists() and clean=={p.name:digest(p) for p in dest.iterdir()}
        return 'refused'
    attempt()
    assert install.current(dest)!=original and digest(dest/BIN)==lock['installed']
    return 'installed'

def dynamic(folder,i,f,q):
    t=Trial(folder,'starter','v0.4')
    k=q['n']
    c=q['count']
    guard=f'x<{k} && d<{k}'
    args='mut x:u8,mut d:u8,b:bool'
    prefix=''
    expr='let _=x+d;'
    last='let _=x-d;' if f else expr
    if i==1:
        guard='x>d'
        expr='let _=x-d;'
        last='let _=d-x;' if f else expr
    if i in (2,3,6,7):
        last=('x' if i%2==0 else 'd')+'='+('255' if f else str(k))+';'
        last=('if b{'+last+'}' if i>=6 else last)+expr
    if i in (4,5):
        args='s:&mut Root,d:u8'
        prefix='pub struct Child{n:u8} pub struct Root{inner:Child} fn set(c:&mut Child){c.n=255;}'
        guard=f's.inner.n<{k} && d<{k}'
        expr='let _=s.inner.n+d;'
        last=(('s.inner=Child{n:255};' if i==4 else 'set(&mut s.inner);') if f else f's.inner.n={k};')+expr
    if i==8:
        args='x:i8,mut d:i8'
        guard=f'x<{k} && x>0 && d<0 && d> -{k}'
        last='d='+('127' if f else str(k))+';'+expr
    if i==9:
        guard=f'x>{255-k} && d>{k}'
        expr='let _=x.wrapping_add(d);'
        last='let _=x+d;' if f else expr
    body=expr*c+last
    if i==10:body=''.join(f'let _=(x+{j})+d;' for j in range(25))
    if i==11:
        args='s:&mut Root,d:u8'
        prefix='pub struct Child{n:u8} pub struct Root{inner:Child} fn pick(s:&mut Root)->&mut Child{&mut s.inner}'
        guard=f'd<{k}'
        body='pick(s).n+=d;'
    t.src.write_text(prefix+SAFE+'pub fn '+q['tag']+'('+args+'){if '+guard+'{'+body+'}}',newline='\n')
    t.cargo('check','--frozen')
    if i<10:
        # Python integers: check every value admitted by each branch, before narrowing.
        pairs=(product(range(k),repeat=2) if i not in (1,8,9) else
               ((x,d) for x in range(256) for d in range(x)) if i==1 else
               product(range(1,k),range(1-k,0)) if i==8 else product(range(256-k,256),range(k+1,256)))
        over=0
        for a,b in pairs:
            if i==1:r=b-a if f else a-b
            elif i==0:r=a-b if f else a+b
            elif i==9:r=a+b if f else (a+b)%256
            elif i==8:r=a+(127 if f else k)
            else:r=(255 if f else k)+(a if i in (3,7) else b)
            over+=not (-128<=r<=127 if i==8 else 0<=r<=255)
        assert bool(over)==f
    rc=2 if i>=10 else int(f)
    d=t.core('check',rc=rc)
    issues=[e for e in d['diagnostics'] if e['severity']!='warning']
    audit('cargo core check --rules v0.4',input=digest(t.src),rc=rc,raw=sha(encode(d)),issues=issues)
    assert d==t.core('check','--cold',rc=rc)
    if rc==1:
        assert any(z['code']=='PANIC' and z['reason']=='OVERFLOW' and q['tag'] in z['symbol'] for z in issues)
        return 'PANIC'
    if i==10:assert any(z['reason']=='DYNAMIC_LIMIT' for z in issues)
    if i==11:assert any(z['code']=='UNKNOWN' and z['reason'] for z in issues)
    return d['status']
