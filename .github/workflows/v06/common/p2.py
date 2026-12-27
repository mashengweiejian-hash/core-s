import collections, json, os, shutil, sys, tempfile, time
from pathlib import Path
m = Path.cwd().resolve()
sys.path.insert(0, str(m / "scripts/v04/m3"))
from replay_coverage import Lab, prepare, SUBJECT, ERROR, HERE, bind, sha
from lab import encode
assert __debug__ and (sys.platform!='darwin' or os.getenv('MAC_DEV_QUEUE')=='1') and os.getenv('CARGO_NET_OFFLINE')=='true'
start = time.monotonic()
versions = ('v0.4','v0.5','v0.6')
cli = Path(sys.argv[1])
locked = sha(cli.read_bytes())
print('cli', locked, 'script', sha(Path(__file__).read_bytes()), flush=True)
assert locked == sys.argv[2]
counts = collections.Counter()
with tempfile.TemporaryDirectory(prefix='p2-') as scratch:
    x = Lab(Path(scratch)/'test',cli)
    assert x.host==sys.argv[3]
    app = prepare(x, 'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);')==1
    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(m/'crates/core-verify/src/adapter.rs',runtime/'adapter.rs')
    bind(x,app/'Cargo.toml','invariant',(HERE/'adapters/starter.rs').read_text())
    src.write_text(clean.replace('return Err(1);','meter.remaining = 0; return Err(1);'), newline='\n')
    assert not x.policy.exists()
    print('input', sha(src.read_bytes()), sha((app/'Cargo.toml').read_bytes()), 'adapter', sha((app/'tests/core_verify.rs').read_bytes()), flush=True)
    records={}
    def trial(label, rule, expect, key=None, reason=None, origin=None):
        cmd=['replay',key] if key else ['verify',SUBJECT,'--seed','7','--mode','invariant']
        rc,d=x.call(*cmd,flags=['--rules',rule,'--schema','core.agent.v3'])
        z=d.get('l2',{})
        print(json.dumps(dict(case=label, origin=origin, rule=rule, exit=rc, state=d.get('status'), reason=z.get('reason'), requested=key, id=z.get('ce_id'),snapshot=d.get('snapshot'),hits=z.get('clause_hits'))),flush=True)
        assert d['schema']=='core.agent.v3' and d['strict_exit_code']==d['effective_exit_code']==rc==expect and not d['waived']
        assert d.get('rules')==('v0.6' if rule=='v0.6' else None)
        assert d['l1']['status']=='PASS' and d['roots'][SUBJECT]['evidence']=='verified' and d['l1']['snapshot']==d['snapshot']==z['snapshot']
        assert d['status']==z['status']==('BOUNDED_PASS','COUNTEREXAMPLE','UNKNOWN')[rc]
        if reason:
            assert rc==2 and z['reason']==reason and not {'attempts','counterexample','ce_id','evidence','reproduced'} & z.keys()
        else:
            assert z['mode']=='invariant' and z['reference_checked'] is False and z['symbol']==SUBJECT
            if key:
                assert z['ce_id']==key and z['scope']=='saved_sequence_only' and z['attempts']==1 and z['reproduced']==(rc==1)
                assert z['origin_snapshot']==records[rule]['snapshot'] and z['original_root']==records[rule]['minimal']['failure']['root']
                assert z['sequence']==records[rule]['minimal']['sequence'] and not z['different_failure']
                if rc==0:
                    assert z['clause_hits']=={ERROR:1}
        counts[label]+=1
        return z
    for rule in versions:
        z=trial('create',rule,1)
        key=z['ce_id']
        rec=z['counterexample']
        assert rec['schema']=='core.ce.v2' and rec['mode']=='invariant' and rec['domain']['protocol']==2
        assert rec['minimal']['sequence']==[dict(op=0,args=[4])] and rec['minimal']['failure']['root']['rule']==ERROR
        assert rec['shrink']['confirmed'] and rec['shrink']['shortlex_minimum']
        [path]=(app/'target/core/v1').glob('*/counterexamples/'+key+'.json')
        data=path.read_bytes()
        assert key=='ce_'+sha(data) and data==encode(rec)
        records[rule]=rec
        trial('same',rule,1,key)
        for other in versions:
            if rule!=other: trial('cross',other,2,key,'REPLAY_BINDING_CHANGED',rule)
        tamper=encode(dict(rec,identity=sha(rec['identity'].encode())))
        alt='ce_'+sha(tamper)
        assert key!=alt
        try:
            path.write_bytes(tamper)
            trial('tamper_original',rule,2,key,'INVALID_RECORD')
        finally:
            path.write_bytes(data)
        with path.with_name(alt+'.json').open('xb') as out:
            out.write(tamper)
        trial('tamper_readdressed',rule,2,alt,'REPLAY_BINDING_CHANGED')
    assert len({r['identity'] for r in records.values()})==len({r['snapshot'] for r in records.values()})==3
    src.write_text(clean,newline='\n')
    for rule,rec in records.items():
        trial('restored',rule,0,'ce_'+sha(encode(rec)))
assert sha(cli.read_bytes())==locked and counts==dict(create=3,same=3,cross=6,tamper_original=3,tamper_readdressed=3,restored=3)
print('PASS',dict(counts), 'cli',locked, 'seconds',round(time.monotonic()-start,3),flush=True)
