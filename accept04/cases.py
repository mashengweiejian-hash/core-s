from apparatus import *

def write(p,text):p.write_text(text,newline='\n')
def build(x,*flags):
    p=x.run('cargo','check','--frozen',*flags)
    audit('cargo check --frozen',rc=p.returncode,src={z.name:digest(z) for z in (x.app/'src').glob('*.rs')},meta=digest(x.app/'Cargo.toml'))
def pair(x,flags=()):
    build(x,*flags)
    result=[]
    for opts in [[],['--cold']]:
        if opts:
            with tempfile.TemporaryDirectory(dir=x.work) as fresh:
                old=x.env.get('CARGO_TARGET_DIR')
                x.env['CARGO_TARGET_DIR']=fresh
                try:d=basic(x,'check','--stats',*flags,*opts)
                finally:
                    if old is None:x.env.pop('CARGO_TARGET_DIR')
                    else:x.env['CARGO_TARGET_DIR']=old
        else:d=basic(x,'check','--stats',*flags,*opts)
        assert d['status'] in ('REJECT','UNKNOWN','CONDITIONAL','PASS')
        if d['coverage']['complete']:complete(d,{k:v['evidence'] for k,v in d['roots'].items()})
        result.append({k:d.get(k) for k in ('snapshot','status','coverage','roots','inventory')})
    assert result[0]==result[1]
    return d
def mixed(x,i,f,q):
    k=q['n']
    ident=q['tag']
    p=x.app/'src/pricing.rs'
    src=p.read_text()
    base='rates::basis(amount)'
    definitions=['','','use rates::levy as '+ident+';\n',f'fn {ident}(n:u32)->u32{{n+{k}}}\n',
        '#[derive(serde::Serialize)] struct Parcel { n:u32 }\n',
        '#[derive(serde::Deserialize)] struct Parcel { n:u32 }\n',
        'struct Seal; impl Drop for Seal{fn drop(&mut self){let _v=Box::new(1u8);}}\n',
        '','','','','']
    bad=['rates::levy(amount)',f'amount+{k}',ident+'(amount)',ident+'(amount)',
        'let _=serde_json::to_string(&Parcel{n:amount}); amount',f'let _=Box::new({k}u32); amount',
        'let _s=Seal; amount','amount.into()', 'rates::levy(amount)',f'amount+{k}',
        'let ptr=rates::basis;ptr(amount)','amount'][i]
    outer=f'fn aux_{ident}(amount:u32)->u32{{{bad}}}\n'
    inject=definitions[i]+outer
    fn=src.replace(base,'amount')
    if i in (8,9):
        inject+=f'#[cfg(feature="external-hot")] fn route(amount:u32)->u32{{{bad}}}\n#[cfg(not(feature="external-hot"))] fn route(amount:u32)->u32{{amount}}\n'
        fn=src.replace(base,'route(amount)')
    write(p,inject+fn)
    clean=pair(x)
    assert clean['roots'][QUOTE]['evidence']==V
    flags=[]
    if f:
        if i in (8,9):flags=['--features','external-hot']
        elif i==11:write(p,inject+fn+'\nmacro_rules! emit {()=>{fn hidden(){}}} emit!();\n')
        else:write(p,inject+src.replace(base,bad))
    d=pair(x,flags)
    if i>=10:
        assert d['status']=='UNKNOWN' and d['strict_exit_code']==2
        assert any(e.get('reason') for e in d['diagnostics'])
        return 'UNKNOWN'
    result=d['roots'][QUOTE]['evidence']
    if f:
        if i in (1,3,5,9):assert any(e['code']==('ALLOC' if i==5 else 'PANIC') for e in d['diagnostics'])
        else:assert d['status']=='UNKNOWN' and d['strict_exit_code']==2
    write(p,inject+fn)
    assert pair(x)['roots']==clean['roots']
    return result

def ffi_data(x,q):
    source=x.work/'fx.rs'
    write(source,'#![no_std]\n#[no_mangle] pub extern "C" fn tariff(x:u32)->u32 {x/'+str(q['count'])+'}\n')
    obj=x.work/'native.o'
    x.run('rustc','--crate-type','lib','--emit=obj',source,'-o',obj)
    lib=x.provider/('tariff.lib' if os.name=='nt' else 'tariff.a')
    ar=shutil.which('llvm-ar') or (shutil.which('ar') if os.name!='nt' else 'C:/Program Files/LLVM/bin/llvm-ar.exe')
    x.run(ar,'crs',lib,obj)
    x.env.update(RUSTFLAGS='-Lnative=.',CARGO_TARGET_DIR=str(x.work/'ffi-target'))
    name=json.dumps(str(lib),ensure_ascii=False)
    write(x.provider/'src/lib.rs',f'#[link(name={name}, kind="static", modifiers="+verbatim")]\nunsafe extern "C" {{ fn tariff(x:u32)->u32; }}\npub fn basis(x:u32)->u32 {{ unsafe {{ tariff(x) }} }}\n')
    return x.original.replace('kind = "rust"','kind = "ffi"')+f'\nabi = "C"\nlink_name = "tariff"\nlibrary = {name}\nlibrary_sha256 = "{digest(lib)}"\nno_callback = true\nno_unwind = true\nmemory = "scalar-only"\nresolution = "static-verbatim"\n'

def boundary(x,i,f,q):
    rate='pricing.rate.v1'
    tag=q['tag']
    meta=ffi_data(x,q) if i in (8,9,10) else x.original
    p=x.app/'src/pricing.rs'
    src=p.read_text()
    expr='rates::basis(amount)'
    ids=[rate]
    if i in (3,4,5,6):
        src='fn '+tag+'(m:u32)->u32{rates::basis(m)}\nfn hop(n:u32)->u32{'+tag+'(n)}\n'+src.replace(expr,'hop(amount)')
        expr='hop(amount)'
    if i in (4,5):
        second='zz.'+tag
        extra=meta[meta.index('[[workspace.metadata.core.trusted_boundary]]'):].replace(rate,second).replace('path = "basis"','path = "levy"')
        meta+='\n'+extra
        ids.append(second)
        src=src.replace(expr,'if amount == '+str(q['n'])+' {rates::levy(amount)} else {'+expr+'}')
    meta=meta.replace('Fee schedule',tag+' tariff')
    write(p,src)
    write(x.manifest,meta)
    grants=x.grants()
    x.install(grants)
    a=pair(x)
    def inspect(d):
        row=d['roots'][QUOTE]
        assert row['evidence']==T and sorted(z['id'] for z in row['boundaries'])==ids and d['status']=='CONDITIONAL'
        snap=['--snapshot',d['snapshot']]
        assert basic(x,'query',QUOTE,*snap,rc=0)['result']==row
        for bid in ids:
            y=basic(x,'impact','boundary:'+bid,*snap,rc=0)['result']
            assert y['roots'][QUOTE]==row and QUOTE in y['dependent_roots']
        if i in (3,4,5,6):assert any(len(site['path'])>=4 for b in row['boundaries'] for site in b['sites'])
        return row['evidence']
    inspect(a)
    if not f:return T
    provider=x.provider/'src/lib.rs'
    original=provider.read_bytes()
    if i==0:write(x.manifest,meta.replace('fn(u32)->u32','fn(u16)->u32'))
    elif i==1:provider.write_bytes(original+b'\npub fn more()->u32{0}\n')
    elif i in (2,3):write(p,src.replace(expr,expr+' + u32::MAX'))
    elif i==4:x.install({})
    elif i in (5,9):x.install({k:dict(v,expires=1) for k,v in grants.items()})
    elif i==6:write(x.manifest,meta.replace('min = 0\nmax','min = 1\nmax'))
    elif i in (7,11):write(x.manifest,meta.replace('writes = []','writes = ["arg0"]' if i==7 else 'writes = ["alias"]'))
    elif i==8:write(x.manifest,meta.replace(digest(x.provider/('tariff.lib' if os.name=='nt' else 'tariff.a')),'f'*64))
    elif i==10:write(x.manifest,meta.replace('static-verbatim','dynamic'))
    if i in (0,6,7,8,10,11):x.install(x.grants())
    for op,target in [('query',QUOTE),('impact','boundary:'+rate)]:
        assert basic(x,op,target,'--snapshot',a['snapshot'],rc=2)['status']=='STALE'
    b=pair(x)
    kind=b['roots'][QUOTE]['evidence']
    if i in (2,3):assert any(z['code']=='PANIC' for z in b['diagnostics'])
    else:assert b['status']=='UNKNOWN' and b['strict_exit_code']==2 and kind=='unknown'
    write(x.manifest,meta)
    write(p,src)
    provider.write_bytes(original)
    x.install(grants)
    restored=pair(x)
    assert restored['roots']==a['roots'] and QUOTE in restored['cache']['executed']
    inspect(restored)
    return kind if i<10 else b['status']

def behavior(x,i,f,q):
    from duplicate_keys import bind
    p=prepare(x,'starter')
    runtime=p/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(pb.ROOT/'crates/core-verify/src/adapter.rs',runtime/'adapter.rs')
    k=q['n']
    larger=k+q['limit']
    source=p/'src/lib.rs'
    clean=source.read_text().replace('pub remaining: u8,','pub remaining: u8, pub mark:u8,')
    event=q['tag']
    atom='on_err:unchanged:meter'
    # Seed 2 starts with debit 1, then an excessive debit. A zero
    # triggers a shorter unrelated failure in all stateful mutations.
    rule=atom if i in (0,1,8,9) else ('always:le:marker:cap' if i in (2,3) else
           'on_ok:count:'+event+':1' if i in (4,5) else 'on_ok:before_event:open:'+event)
    bad='if amount == 0 {return Ok(());} ' if i in (0,1,8,9) else ''
    if i in (0,1,8,9):
        broken=clean.replace('return Err(1);','if meter.remaining < '+str(k)+' {meter.remaining = '+str(k+1 if i%2 else 0)+';} return Err(1);')
        second='on_ok:count:'+event+':1'
        clean=clean.replace('    Ok(())','    meter.mark = 1; Ok(())')
        broken=broken.replace('    Ok(())','    meter.mark = 1; Ok(())').replace('let next =',bad+'let next =')
    else:
        second=rule
        clean=clean.replace('    Ok(())','    meter.mark = 1; Ok(())')
        broken=clean.replace('meter.mark = 1;',f'if amount == 1 {{meter.mark = {k+1};}} else {{meter.mark = 1;}}')
    if i==10:second='always:unsupported:marker:cap'
    observe='s.mark.to_string()' if i!=11 else '"[[0]]".into()'
    wrong='vec![]' if i%2==0 else 'vec!["EVENT","EVENT"]'
    if i in (6,7):wrong='vec!["EVENT","open"]' if i==6 else 'vec!["EVENT"]'
    adapter=r'''
#[path="runtime/adapter.rs"] mod adapter;
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
fn main(){
 adapter::drive(&[(SPEND.1,&[&[0,1,HIGH]])],&["RULE"],
 ||Meter{remaining:CAP,mark:0},|s|vec![("meter",s.remaining.to_string()),("marker",OBS),("cap","CAP".into())],
 |s,_,a|{
   s.mark=0;
   let code=(SPEND.2)(s,a[0] as u8).err().unwrap_or(0);
   let events=match s.mark {0=>vec![],1=>vec!["open","EVENT"],_=>WRONG};
   (code.into(),events)
 });
}
'''.replace('HIGH',str(larger)).replace('CAP',str(k)).replace('OBS',observe).replace('WRONG',wrong).replace('EVENT',event).replace('RULE',second)
    bind(x,p/'Cargo.toml','invariant',adapter)
    write(source,broken if f else clean)
    build(x)
    x.run('cargo','test','--no-run','--test','core_verify','--frozen')
    cmd=['verify','meter::spend','--seed','2','--mode','invariant']
    v=basic(x,*cmd,rc=2 if i>=10 else int(f))
    z=v['l2']
    if i>=10:
        assert z['reason'] in ('INVALID_OBSERVER','INVALID_RULE') and z['status']=='UNKNOWN'
        return v['status']
    if not f:
        assert z['reference_checked'] is False and z['clause_hits'][rule]>0
        return v['status']
    ce=z['counterexample']
    m=ce['minimal']
    def cause(seq):
        balance=k
        for n in seq:
            if rule!=atom:
                if n==1:return rule
            elif n==0:return 'unrelated'
            if n>balance:
                if rule==atom and balance<k:return rule
            else:balance-=n
    shortest=next(s for depth in range(1,4) for s in product([0,1,larger],repeat=depth) if cause(s)==rule)
    audit('independent-shortlex',failure=m['failure']['root'],sequence=m['sequence'],shrink=ce['shrink'],oracle=shortest)
    assert m['failure']['root']['rule']==rule and ce['shrink']['shortlex_minimum']
    assert m['sequence']==[{'op':0,'args':[n]} for n in shortest]
    if rule==atom:assert ce['shrink']['different_roots_skipped'] and len(shortest)==2
    key=z['ce_id']
    assert basic(x,'replay',key,rc=1)['l2']['reproduced']
    write(source,clean)
    fixed=basic(x,'replay',key,rc=0)
    assert fixed['status']=='BOUNDED_PASS' and fixed['l2']['ce_id']==key and fixed['l2']['clause_hits'][rule]>0
    assert basic(x,*cmd,rc=0)['status']=='BOUNDED_PASS'
    return v['status']

def advisory(x,i,f,q):
    ledger=x.app/'src/ledger.rs'
    add='invoice_import::ledger::'+q['tag']
    extra={add:'literal_shift'} if i in (1,3) else {}
    clause='\n'+SAFE+'pub fn '+q['tag']+'()->u32{'+str(q['n'])+'u32 << 1u32}\n'
    src=ledger.read_text()
    if extra:write(ledger,src+clause)
    else:write(ledger,src+'\nfn '+q['tag']+'(){}\n')
    d=basic(x,'check',rc=2)
    waiver(x,d['snapshot'],extra,expiry=1 if i==0 and f else 1893456000)
    before=digest(x.policy)
    if f:
        if i==1:write(ledger,src+clause+clause.replace(q['tag'],q['tag']+'next'))
        if i==2:write(ledger,src.replace('#[core_contracts::contract(no_alloc, no_panic)]\npub fn covers','pub fn covers')+'\nfn '+q['tag']+'(){}\n')
        if i==3:write(ledger,src+clause.replace('<< 1u32','/ 0u32'))
    plain=basic(x,'check','--stats')
    code=plain['strict_exit_code']
    d=basic(x,'check','--stats','--advisory')
    assert plain['status']==d['status'] and code==d['strict_exit_code']
    assert d['waived']==(not f) and not d['cache']['published'] and before==digest(x.policy)
    assert not basic(x,'check','--stats',rc=code)['cache']['reused']
    return d['effective_exit_code']

def privacy(x,i,f,q):
    label=q['tag']+('right' if f else 'left')
    if i==2:write(x.manifest,x.original.replace('pricing.rate.v1','private.'+label))
    else:
        p=x.app/'src/report.rs'
        if i==0:
            write(p,p.read_text()+'\nfn '+label+'(){}\n')
        if i==1:
            lines=['\n'+SAFE+'pub fn '+label+str(n)+'(amount:u32)->u32{amount}\n' for n in range(q['limit'] if f else 1)]
            write(p,p.read_text()+''.join(reversed(lines)))
        if i==3:write(p,p.read_text()+'\nfn sample(){let '+label+'='+str(q['n'])+'u32;}\n')
    x.install(x.grants())
    cfg=x.work/'public.json'
    save(cfg,dict(symbols=[DEBIT,QUOTE],bindings=[],paths=[],terminals=[],numeric_actions=False,boundaries=[]))
    env=x.env|dict(CORE_PUBLIC_POLICY=str(cfg),CORE_AGENT_SCHEMA='core.agent.v3')
    p=x.run(sys.executable,'-I',pb.AGENT,'check',env=env,check=False)
    audit('agent check',rc=p.returncode,sha=sha(p.stdout))
    assert p.returncode==2 and json.loads(p.stdout)['schema']=='core.public.v3'
    assert not any(b in p.stdout for b in [label.encode(),b'private.',b'warning',b'cache',b'snapshot',b'pricing.rate',b'elapsed_ms',b'src/'])
    path=OUT/'views'/case['id']
    path.parent.mkdir(exist_ok=True)
    with path.open('xb') as stream:stream.write(p.stdout)
    if f:assert p.stdout==(path.parent/(path.name[:-1]+'0')).read_bytes()
    return 'same'

def version(x,i,f,q):
    src=x.app/'src/report.rs'
    write(src,src.read_text()+'\nfn '+q['tag']+'(){}\n')
    if i==0:
        doc=basic(x,'check',rc=2,flags=['--rules','v0.4','--schema','core.agent.v2'] if f else FLAGS)
        if f:
            assert doc['status']=='UNKNOWN' and 'REQUIRES_CORE_AGENT_V3' in [s.get('reason') for s in doc['diagnostics']]
        else:assert doc['status']=='CONDITIONAL' and doc['roots'][QUOTE]['evidence']==T
    else:
        setup_binding(x,'invariant','reference' if f else 'invariant')
        b=basic(x,'verify',DEBIT,'--mode','invariant','--seed',str(q['n']),rc=2 if f else 0)
        assert b['status']==('UNKNOWN' if f else 'BOUNDED_PASS')
    return 'blocked' if f else 'negotiated'

def setup_binding(x,mode,declared=None,metadata=''):
    tests=x.app/'tests'
    if mode=='invariant':
        shutil.copyfile(pb.HERE/'adapters/invoice-import.rs',tests/'core_verify.rs')
        (tests/'runtime').mkdir()
        shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs',tests/'runtime/adapter.rs')
    write(x.manifest,x.original+metadata+pb.binding(tests,declared or mode))

def candidate(x,i,f,q):
    import check_m3 as m
    from witness import Watch
    mode='invariant' if i%2 else 'reference'
    ticket=i<2
    regular=x.work/'regular'
    x.env['CARGO_TARGET_DIR']=str(regular)
    x.env.pop('CARGO_PROFILE_DEV_DEBUG',None)
    if ticket:
        p=prepare(x,'starter')
        (p/'tests').rename(x.work/'detached')
        manifest=p/'Cargo.toml'
        write(manifest,manifest.read_text().split('[[test]]')[0])
        src=p/'src/lib.rs'
        code='MUST_EXIT'
        name=q['tag']
        body=m.OPEN.replace('pay',name)+m.LEAK
        if f:body=body.replace('pub fn '+name,'fn '+name)
        if i==1:body=body.replace('Ticket','Device').replace('phase','progress')
        scope='meter::run'
    else:
        src=x.app/'src/ledger.rs'
        code='ALLOC' if i<4 else 'PANIC'
        bug='let _ = Box::new(amount);' if i<4 else 'let _ = amount + '+str(q['n'])+';'
        body=src.read_text().replace('{\n    amount\n}', '{\n    '+bug+'\n    amount\n}')
        body+='\n'+SAFE+'pub fn exact(amount:u32)->u32{amount}\n'
        if f:body=body.replace('return Err(1);','balance.cents = 0; return Err(1);')
        setup_binding(x,mode,metadata=pb.SUBSTITUTION)
        scope=DEBIT
    write(src,body)
    build(x)
    def one(label,*opts):
        watch=Watch(x.app)
        try:
            d=basic(x,'check','--stats','--preview-stats',*opts,rc=1)
            assert not watch.changed()
        finally:watch.close()
        assert not list(x.app.parent.glob('.core-preview-*')) and not list(regular.rglob('ce_*.json'))
        [a]=[v for v in d['diagnostics'] if v.get('code')==code and v.get('symbol')==scope]
        ops=a['available_operations']
        cache=d['preview_cache']
        audit('lane-'+label,source=digest(src),rc=1,ops=ops,stats=cache,advice=d['cache']['advice'],writes=0)
        if label=='off':
            assert not ops and not cache and not d['cache']['advice']['attempts']
        else:
            assert a['operations_status']=='complete'
            if f:
                assert not ops
                if not ticket:assert d['cache']['advice']['counterexamples']==1
            elif ticket:assert ops==[m.insert('meter::'+name)]
            else:pb.proof(a,mode)
            if ticket and f:assert not cache and not d['cache']['advice']['attempts']
            else:
                assert len(cache)==1 and cache[0]['source']==dict(cold='disabled',warm='built',hit='hit',fault='unavailable')[label]
                assert d['cache']['advice']['adapter_builds']==int(not ticket)
        return d['roots'],a
    clean,off=one('off','--no-suggestions')
    cold=one('cold','--preview-cache','off')
    warm=one('warm')
    hot=one('hit')
    marker=x.home/'.core-s-pins-v1/pending'
    if not marker.parent.exists():marker.parent.mkdir(mode=0o700)
    marker.write_bytes(b'foreign')
    fallback=one('fault')
    assert marker.read_bytes()==b'foreign'
    assert warm==hot==cold==fallback and clean==cold[0]
    if f:return 'empty'
    [op]=cold[1]['available_operations']
    interval=cold[1]['site']
    text=op['call_path']+'('+','.join(op['arguments'])+')'+(';' if ticket else '')
    a=interval['start']
    b=interval.get('end',a)
    edit=src.read_bytes()[:a]+text.encode()+src.read_bytes()[b:]
    fix=Lab(x.work.parent/'independent',NEW)
    fix.install(fix.grants())
    path=prepare(fix,'starter') if ticket else fix.app
    (path/'Cargo.toml').write_bytes((x.app/'Cargo.toml').read_bytes())
    if ticket:(path/'tests').rename(fix.work/'detached')
    else:
        if mode=='invariant':setup_binding(fix,mode,metadata=pb.SUBSTITUTION)
    (path/'src'/src.name).write_bytes(edit)
    build(fix)
    doc=basic(fix,'check','--cold',rc=0 if ticket else 2)
    assert set(doc['roots'])==set(clean) and doc['roots'][scope]['evidence']=='verified'
    if not ticket:
        assert doc['status']=='CONDITIONAL' and doc['roots'][QUOTE]['evidence']==T
        assert basic(fix,'verify',scope,'--seed','7',*(['--mode','invariant'] if mode=='invariant' else []),rc=0)['status']=='BOUNDED_PASS'
    return 'exact'

def main():
    manifest=read(OUT/'received/cases.json')['records']
    lock=read(OUT/'receipt.json')
    assert len(manifest)==144 and len(set(c['id'] for c in manifest))==144
    funcs=dict(native=native_site,reuse=reuse,install=install_site,dynamic=dynamic,mixed=mixed,
               boundary=boundary,behavior=behavior,candidate=candidate,privacy=privacy,advisory=advisory,version=version)
    for entry in manifest:
        case.clear()
        case.update(entry)
        ids.clear()
        note('site-'+case['id'])
        assert pins()==lock['pins']
        start=time.monotonic()
        with tempfile.TemporaryDirectory(dir=LAB) as tmp:
            folder=Path(tmp).resolve()
            args=case['i'],case['fault'],case['parameters']
            family=case['family']
            assert LAYOUT[family][args[0]]==case['variant']
            arg=folder
            if family not in ['native','reuse','install','dynamic']:
                arg=Lab(folder/'s',NEW)
                arg.install(arg.grants())
                runner=arg.run
                def observed(*cmd,**kw):
                    p=runner(*cmd,**kw)
                    audit('subprocess',name=Path(cmd[0]).name,request_sha=sha(encode(list(map(str,cmd[1:])))),rc=p.returncode,raw=sha(p.stdout))
                    return p
                arg.run=observed
            try:got=funcs[family](arg,*args)
            except Exception as err:
                note('first-error',site=case['id'],kind=type(err).__name__,seconds=time.monotonic()-start,hashes=ids)
                raise
            row=dict(host=HOST,input=sha(encode(case)),rules='v0.4',**case,actual=got,elapsed=time.monotonic()-start,
                     bytes=sum(z.stat().st_size for z in folder.rglob('*') if not z.is_symlink() and z.is_file()),observations=ids)
            with ledger.open('ab') as out:out.write(encode(row)+b'\n')
            assert got==case['want'] and ids
        assert pins()==lock['pins']
    note('ledger-closed',count=144,sha=digest(ledger))
if __name__=='__main__':
    try:main()
    except Exception as e:fail(e)
