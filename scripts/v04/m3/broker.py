import copy, json, os, subprocess
from views import DEB,QUO,waiver
from pairs import *

def run(x):
    path=ROOT/'skills/core-rust/scripts'
    sys.path.insert(0,str(path))
    import agent
    policy=x.work/'operator.json'
    ids=['pricing.rate.v1']
    policy.write_bytes(json.dumps(dict(symbols=[DEB,QUO],bindings=[],paths=[],terminals=[],numeric_actions=False,boundaries=[])).encode())
    env=x.env|dict(CORE_PUBLIC_POLICY=str(policy),CORE_AGENT_SCHEMA='core.agent.v3')
    def call(code,*cmd):
        p=x.run(sys.executable,'-I',path/'agent.py',*cmd,check=False,env=env)
        r=json.loads(p.stdout)
        assert r['schema']=='core.public.v3' and p.returncode==code,(code,cmd,p.returncode,r.get('code'))
        assert not any(k in p.stdout for k in [b'private_label',b'cache',b'warning',b'snapshot',b'elapsed_ms',b'pricing.rate.v1'])
        if code!=3:
            assert r['roots'][QUO]==dict(evidence='trusted_boundary',boundaries=[],restricted=True,
                                        waiver='approved_condition' if r['waived'] else None)
        x.record('public-'+cmd[0],code=code,digest=sha(p.stdout))
        return p.stdout
    x.install(x.grants())
    rules=agent.policy(policy,True)
    b=x.call('check')[1]
    waiver(x,b['snapshot'])
    base=call(2,'check')
    call(0,'check','--advisory')
    src=x.app/'src/report.rs'
    orig=src.read_text()
    for count in (1,9):
        src.write_text(orig+''.join(f'\nfn private_label_{i}(){{}}\n' for i in range(count)),newline='\n')
        assert call(2,'check')==base
    src.write_text(orig,newline='\n')
    for suffix in ('aaa','zzz'):
        x.manifest.write_text(x.original.replace('pricing.rate.v1','private.'+suffix), newline='\n')
        x.install(x.grants())
        alt=call(2,'check')
        assert alt==base and b'private.' not in alt
    x.manifest.write_text(x.original,newline='\n')
    x.install(x.grants())
    call(0,'query',QUO)
    call(0,'impact',DEB)
    call(0,'verify',DEB,'--seed','3')
    call(2,'verify',QUO,'--seed','3')
    call(3,'verify',QUO,'--seed','3','--advisory')
    call(3,'impact','boundary:'+ids[0])
    for change in ('schema','coverage','extra','boundary','root','code','waived','status'):
        bad=copy.deepcopy(b)
        if change=='schema':bad['schema']='core.agent.v4'
        elif change=='boundary':bad['roots'][QUO]['boundaries'][0]['extra']=True
        elif change=='root':bad['roots'][DEB]['extra']=True
        elif change=='coverage':bad['coverage']['unreviewed']=1
        elif change=='code':bad['effective_exit_code']=0
        elif change=='status':bad['status']='PASS'
        else:bad[change]=True
        try:agent.public_v3(bad,rules,2)
        except (AssertionError,ValueError,KeyError):continue
        raise AssertionError(change)
    forged=copy.deepcopy(b)
    forged.update(waived=True, effective_exit_code=0,waiver_reasons={DEB:'approved_condition'})
    try: agent.public_v3(forged,rules,0)
    except ValueError:pass
    else:raise AssertionError('wrong root waiver')
    x.record('broker-complete',mutants=9,private_names=2,private_counts=[1,9])
if __name__=='__main__':run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
