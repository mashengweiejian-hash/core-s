"""Hand-authored 24 operation witnesses. Exact sets include terminal/argument mapping."""
seed="""pub enum Stage{Open,Done,Closed}
#[core_contracts::contract(resource(state=phase,initial=Open,terminal(Done,Closed)))]
pub struct Token{phase:Stage}
pub struct Book{pub n:u8}
"""
att='#[core_contracts::contract(no_alloc,no_panic,must_consume(t))]\n'
close=att+'pub fn finish(mut t:Token){ t.phase=Stage::Done; }\n'
from run import *

def validate(b,src,dest):
 dest.mkdir()
 h=sha(b)
 with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
    p=P(tmp)
    stage(p,src)
    d=p/'demo'
    shutil.copytree(src/'demo',d)
    impl=d/'backend/src/scale.rs'
    user=d/'front/src/lib.rs'
    manifest=d/'front/Cargo.toml'
    config=manifest.read_text()
    with open(d/'backend/Cargo.toml','a') as f:f.write('\n[features]\nx=[]\n')
    stub='use meter::scale::Token;\n'+att+'pub fn run(t:Token){}'
    feature='#[cfg(feature="x")]\n'+close
    cargo(d,'generate-lockfile')
    def test(title,provider=close,name='finish',dep='meter',flags=(),allow=True):
        impl.write_text(seed+provider)
        user.write_text(stub.replace('meter',dep))
        manifest.write_text(config.replace('meter',dep))
        args=list(flags)
        a=run(d,b,'check','--stats',*args)
        c=run(d,b,'check','--cold',*args)
        assert a['binary']==c['binary']==h
        obj=a['response'].copy()
        cache=obj.pop('cache')
        assert not cache['published'] and obj==c['response']
        assert a['exit']==1, (title,obj['diagnostics'][-1])
        err=next(v for v in obj['diagnostics'] if v['symbol']=='units_front::run')
        assert err['code']=='MUST_EXIT'
        ops=err['available_operations']
        assert [z['call_path'] for z in ops]==(['::'+dep+'::scale::'+name] if name else []),(title,err)
        if name:assert ops[0]['arguments']==['t'] and ops[0]['establishes']==[dict(resource='t',terminal='Done')]
        q=run(d,b,'query','units_front::run',*args)
        assert q['exit']==1 and 'result' not in q['response']
        save(dest/(title+'.json'),dict(incremental=a,cold=c,query=q))
        return ops
    for k,first,changed in [
     ('new',('',None),(close,'finish')),
     ('delete',(close,'finish'),('',None)),
     ('rename',(close,'finish'),(close.replace('finish','release'),'release')),
     ('private',(close,'finish'),(close.replace('pub fn finish','fn hidden'),None)),
     ('contract',(close,'finish'),(close.replace(',must_consume(t)',''),None)),
     ('body',(close,'finish'),(close.replace('t.phase=Stage::Done;',''),None)),
     ('dep',(close,'finish'),(close,'finish','renamed')),
     ('feature',(feature,None),(feature,'finish','meter',['--features','units-backend/x']))]:
       for n,v in enumerate([first,changed,first]):
          test(k+str(n),*v)
       print(k,flush=True)
    test('policy',close,None,flags=['--allow-operation','other::unavailable'])
    for key in ['private_a','private_b']:
        assert test(key,close.replace('pub fn finish','fn '+key),None)==[]
    impl.write_text(seed+close)
    user.write_text(stub.replace('t:Token){}','t:Token){meter::scale::finish(t);}'))
    ok=run(d,b,'check','--stats')
    assert ok['exit']==0 and ok['response']['cache'].get('previews',0)==0
    save(dest/'green.json',ok)
    test('revoked')
    prev=run(d,b,'query','units_front::run','--snapshot',ok['response']['snapshot'])
    assert prev['response']['status']=='STALE' and 'result' not in prev['response']
    save(dest/'stale.json',prev)
    q=p/'queue-demo'
    shutil.copytree(src/'queue-demo',q)
    f=q/'permit/src/lib.rs'
    initial=f.read_text()
    for code in [6,9]:
      for label,statement,rc in [('leak','pool::record(log,23);',1),('append','pool::record(log,23);restore(guard,log);',0),('replace','restore(guard,log);',0)]:
        f.write_text(initial+'''
#[core_contracts::contract(no_alloc,no_panic,must_consume(guard))]
pub fn settle(guard:Guard,log:&mut Journal,reason:u8){
  if reason=='''+str(code)+'{'+statement+'return;}restore(guard,log);}\n')
        td=q/'permit/tests'
        td.mkdir(exist_ok=True)
        (td/'event.rs').write_text('''use permit::*;
#[test] fn ledger(){for reason in 0..=255u8 {
 let mut l=pool::Journal{first:0,prior:0,last:0};
 let t=reserve(&mut l);settle(t,&mut l,reason);
 assert_eq!([l.first,l.prior,l.last],[0,13,23]);}}''')
        cargo(q,'generate-lockfile')
        res=run(q,b,'check','--stats')
        assert res['exit']==rc,res
        if rc:assert [op['symbol'] for row in res['response']['diagnostics'] for op in row.get('available_operations',[])]==['permit::restore']
        rt=cargo(q,'test','--frozen','-p','permit','--test','event',rc=101 if label=='append' else 0)
        if label=='append':assert '[13, 23, 23]' in rt.stdout
        save(dest/(str(code)+label+'.json'),dict(check=res,test=rt.returncode,events=rt.stdout))
    print('OK',h)
