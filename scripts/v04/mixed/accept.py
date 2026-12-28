"""M2 public developer checks only. Fresh private account per invocation."""
import json
from pathlib import Path
import sys

from lab import DEBIT, FLAGS, QUOTE, T, V, Lab, encode, sha

COVERS = 'invoice_import::ledger::covers'
REVERSE = 'invoice_import::ledger::reverse'
RATE = 'pricing.rate.v1'
BASE = {DEBIT:V, COVERS:V, REVERSE:V, QUOTE:T}
U = 'unknown'


def reasons(doc):
    return [d['reason'] for d in doc['diagnostics'] if d['severity']!='warning']


def expect(x,case,args,code,status,**kw):
    actual,doc=x.call(*args,**kw)
    x.record(case,expected=[code,status],actual=[actual,doc['status']],raw=sha(encode(doc)),
             snapshot=doc.get('snapshot'),coverage=doc.get('coverage'),reasons=reasons(doc),
             states={k:v['evidence'] for k,v in doc.get('roots',{}).items()})
    assert (actual,doc['status'])==(code,status), (case,actual,doc['status'],reasons(doc))
    return doc


def complete(doc,states):
    assert {k:v['evidence'] for k,v in doc['roots'].items()}==states
    c=doc['coverage']
    assert c['complete'] and c['R']==sum(c[k] for k in 'VTUF')==len(states)
    assert c['N']==c['R']+c['support']+c['skipped']
    assert c['V']==sum(v==V for v in states.values())
    for root in doc['roots'].values():
        if root['evidence']==V:
            assert root['boundaries']==[] and not root['unresolved']
        if root['evidence']==T:
            assert root['boundaries'] and root['inferred'] is None
            assert all(b['reason'] is None and b['sites'] for b in root['boundaries'])


def pair(x,name,states,extra=(),expected=None):
    code,status=(1,'REJECT') if 'violation' in states.values() else (2,'UNKNOWN') if U in states.values() else (
        (2,'CONDITIONAL') if T in states.values() else (0,'PASS'))
    rows=[]
    for cold in (False,True):
        args=['check','--stats',*extra]+(['--cold'] if cold else [])
        doc=expect(x,name+('-cold' if cold else '-normal'),args,code,status)
        complete(doc,states)
        assert not doc['cache']['published'] and not doc['cache']['reused']
        assert set(doc['cache']['executed'])==states.keys()
        if expected:
            assert expected in reasons(doc) or expected in [d['code'] for d in doc['diagnostics']]
        rows.append({k:doc[k] for k in ('roots','coverage','inventory','snapshot','status')})
    assert rows[0]==rows[1]
    return doc


def stale(x,name,ref):
    for cmd,label in [('query',QUOTE),('impact','boundary:'+RATE)]:
        d=expect(x,name+'-'+cmd,[cmd,label,'--snapshot',ref],2,'STALE')
        assert 'result' not in d and 'roots' not in d


def preflight(x):
    doc=expect(x,'no-build-grant',['check'],2,'UNKNOWN')
    assert reasons(doc)==['UNAPPROVED_BUILD'] and not (x.app/'target/debug').exists()
    x.install({},build={k:v for k,v in x.build.items() if not k.startswith('serde_derive-')})
    assert reasons(expect(x,'missing-derive',['check'],2,'UNKNOWN'))==['UNAPPROVED_BUILD']
    x.install({})
    script=x.app/'build.rs'
    script.write_text('fn main(){std::fs::write("executed",b"!").unwrap();}', newline='\n')
    assert reasons(expect(x,'workspace-script',['check'],2,'UNKNOWN'))==['UNAPPROVED_BUILD']
    assert not (x.app/'executed').exists()
    script.unlink()
    injector=x.provider/'build.rs'
    injector.write_text('fn main(){std::fs::write("ran",b"!").unwrap();}', newline='\n')
    assert reasons(expect(x,'path-script',['check'],2,'UNKNOWN'))==['UNAPPROVED_BUILD']
    assert not (x.provider/'ran').exists()
    injector.unlink()
    x.policy.chmod(0o600)
    assert reasons(expect(x,'writable-policy',['check'],2,'UNKNOWN'))==['UNPROTECTED_POLICY']
    x.policy.chmod(0o400)
    assert not (x.app/'target/debug').exists()
    macro=x.work/'repo/crates/core-contracts/src/lib.rs'
    raw=macro.read_bytes()
    macro.write_bytes(raw+b'\n// substituted\n')
    assert reasons(expect(x,'sdk-substitution',['check'],2,'UNKNOWN'))==['MACRO_CONTENT_MISMATCH']
    macro.write_bytes(raw)
    for i,flags in enumerate(([],['--rules','v0.4'],['--schema','core.agent.v2','--rules','v0.4'])):
        d=expect(x,'older-'+str(i),['check'],2,'UNKNOWN',flags=flags)
        assert reasons(d)==['REQUIRES_CORE_AGENT_V3']
    expect(x,'bad-negotiation',['check'],3,'ERROR',flags=['--rules','v0.3','--schema','core.agent.v3'])
    assert not (x.app/'target/debug').exists()
    x.run('cargo','fmt','--all','--check')
    x.run('cargo','test','--workspace','--frozen')
    x.run('cargo','clippy','--workspace','--all-targets','--frozen','--','-D','warnings')
    x.record('cargo-test-frozen')


def blocked_l2(x, name, command):
    doc=expect(x,name,command,2,'CONDITIONAL',cargo=True)
    complete(doc,BASE)
    assert doc['workspace_status']=='CONDITIONAL'
    assert doc['l2']==dict(status='NOT_RUN',reason='L1_REQUIRED',executed=False)


def exercise_debit(x,args,workspace_status):
    ledger=x.app/'src/ledger.rs'
    pristine=ledger.read_bytes()
    src=pristine.decode('utf-8')
    ledger.write_text(src.replace('return Err(1);','balance.cents = 0; return Err(1);'), newline='\n')
    fail=expect(x,'write-before-error',args,1,'COUNTEREXAMPLE',cargo=True)
    assert fail['workspace_status']==workspace_status
    key=fail['l2']['ce_id']
    record=fail['l2']['counterexample']['minimal']
    assert len(record['sequence'])==1 and 'unchanged' in str(record['failure']['root'])
    replay=['replay',key]
    again=expect(x,'reproduced',replay,1,'COUNTEREXAMPLE',cargo=True)
    assert again['l2']['reproduced'] and not again['l2']['different_failure']
    # Preserve byte offsets in root evidence. Windows text mode adds CRs.
    ledger.write_bytes(pristine)
    assert ledger.read_bytes()==pristine
    fixed=expect(x,'fixed',replay,0,'BOUNDED_PASS',cargo=True)
    assert fixed['l2']['ce_id']==key and not fixed['l2']['reproduced']
    ok=expect(x,'full',args,0,'BOUNDED_PASS',cargo=True)
    assert ok['l2']['attempts']==411 and ok['workspace_status']==workspace_status
    x.record('l2',root=record['failure']['root'],actions=record['sequence'],attempts=411,ce=key)
    return replay


def main_flow(x):
    preflight(x)
    missing=pair(x,'build-only',BASE|{QUOTE:U},expected='BOUNDARY_UNAPPROVED')
    grants=x.grants()
    x.install(grants)
    stale(x,'approved',missing['snapshot'])
    d=pair(x,'authorized',BASE)
    c=d['coverage']
    assert (c['N'],c['R'],c['V'],c['T'],c['support'],c['skipped'],c['generated'])==(11,4,3,1,1,6,1)
    assert d['inventory']['support']==['invoice_import::ledger::due']
    assert set(d['inventory']['skipped'])=={'invoice_import::'+f for f in [
        'decode::parse','decode::post','decode::read_batch','report::receipt','report::summarize','report::encode']}
    snap=d['snapshot']
    cli=expect(x,'cargo-core-check',['check'],2,'CONDITIONAL',cargo=True)
    assert cli['roots']==d['roots']
    for command,name in [('query',QUOTE),('impact','boundary:'+RATE),('impact',QUOTE)]:
        doc=expect(x,'cargo-core-'+command+name.split(':')[-1],[command,name,'--snapshot',snap],0,'FOUND',cargo=True)
        assert doc['workspace_status']=='CONDITIONAL'
        result=doc['result']
        if command=='query':
            assert result==d['roots'][QUOTE] and result['boundaries'][0]['id']==RATE
        else:
            assert result['dependent_roots']==[QUOTE] and result['roots'][QUOTE]==d['roots'][QUOTE]
    args=['verify',DEBIT,'--seed','27']
    if FLAGS[1]=='v0.8':
        # Any T blocks L2 for the entire v0.8 workspace, including V siblings.
        blocked_l2(x,'no-trusted-l2',['verify',QUOTE,'--seed','27'])
        blocked_l2(x,'no-sibling-l2',args)
        # A separate all-V control in the disposable copy exercises real L2.
        pricing=x.app/'src/pricing.rs'
        original=pricing.read_bytes()
        assert original.count(b'rates::basis(amount)')==1
        try:
            pricing.write_bytes(original.replace(b'rates::basis(amount)',b'amount'))
            pure=expect(x,'independent-control',['check'],0,'PASS',cargo=True)
            complete(pure,BASE|{QUOTE:V})
            assert pure['snapshot']!=snap
            replay=exercise_debit(x,args,'PASS')
        finally:
            pricing.write_bytes(original)
        restored=expect(x,'restored-conditional',['check'],2,'CONDITIONAL',cargo=True)
        assert restored['snapshot']==snap and restored['roots']==d['roots']
        blocked_l2(x,'no-trusted-replay',replay)
    else:
        notrun=expect(x,'no-trusted-l2',['verify',QUOTE,'--seed','27'],2,'NOT_RUN',cargo=True)
        assert notrun['l2']['status']=='NOT_RUN' and notrun['workspace_status']=='CONDITIONAL'
        exercise_debit(x,args,'CONDITIONAL')
    return d,grants


def mutations(x,d,grants):
    snap=d['snapshot']
    report=x.app/'src/report.rs'
    src=report.read_text()
    report.write_text(src.replace('fee=', 'charge='), newline='\n')
    changed=pair(x,'peripheral-edit',BASE)
    assert changed['snapshot']!=snap
    assert changed['roots']==d['roots'], sorted(
        (root,k) for root,row in d['roots'].items() for k in row if row[k]!=changed['roots'][root][k])
    report.write_text(src+'\npub fn broken()->u8{true}\n', newline='\n')
    bad=expect(x,'peripheral-rustc',['check'],1,'REJECT')
    assert not bad['coverage']['complete'] and any(v['code']=='E0308' for v in bad['diagnostics'])
    report.write_text(src, newline='\n')
    pair(x,'feature-edge',BASE|{DEBIT:U,QUOTE:U},['--features','external-hot'],'UNMODELED_EXTERNAL')
    stale(x,'feature-disabled',expect(x,'feature-enabled',['check','--features','external-hot'],2,'UNKNOWN')['snapshot'])
    unknown=BASE|{QUOTE:U}
    x.install({})
    stale(x,'revoked',snap)
    pair(x,'revoke',unknown,expected='BOUNDARY_UNAPPROVED')
    x.install(grants)
    assert pair(x,'restored',BASE)['roots']==d['roots']
    for case,old,new,why in (
        ('expired','1893456000','1600000000','BOUNDARY_EXPIRED'),
        ('version','version = "1"','version = "2"','BOUNDARY_UNAPPROVED'),
        ('review','Fee schedule','New schedule','BOUNDARY_UNAPPROVED'),
        ('signature','fn(u32)->u32','fn(u16)->u32','BOUNDARY_SIGNATURE'),
        ('target',x.host,'unknown-unknown','BOUNDARY_TARGET'),
        ('roots',QUOTE,DEBIT,'BOUNDARY_ROOT'),
        ('unproved','min = 0\nmax','min = 1\nmax','BOUNDARY_PRECONDITION'),
        ('writes','writes = []','writes = ["arg0"]','BOUNDARY_EFFECTS'),
        ('cannot-discharge','writes = []','writes = []\nmust_consume = ["x"]','BOUNDARY_EFFECTS'),
        ('package','package_version = "1.0.0"','package_version = "1.0.1"','BOUNDARY_IDENTITY'),
    ):
        assert x.original.count(old)==1
        x.manifest.write_text(x.original.replace(old,new), newline='\n')
        if case not in ('review','version'):
            x.install(x.grants())
        stale(x,case,snap)
        b=pair(x,case,unknown,expected=why)
        assert all(d['roots'][k]==b['roots'][k] for k in BASE if k!=QUOTE)
        x.manifest.write_text(x.original, newline='\n')
        x.install(grants)
        assert expect(x,case+'-restored',['check'],2,'CONDITIONAL')['roots']==d['roots']
    provider=x.provider/'src/lib.rs'
    original=provider.read_text()
    provider.write_text(original.replace('points / 100','points'), newline='\n')
    stale(x,'dependency-digest',snap)
    pair(x,'unapproved-change',unknown,expected='BOUNDARY_UNAPPROVED')
    x.install(x.grants())
    simulated=pair(x,'promise-breach',BASE)
    assert simulated['roots'][QUOTE]['evidence']==T
    provider.write_text(original, newline='\n')
    x.install(grants)
    pair(x,'final-restored',BASE)


if __name__=='__main__':
    from variants import variants
    from ffi import ffi
    if sys.argv[3:] in (["--v05"], ["--v06"], ["--current"]):
        # Separate process. Bind the approval digest and the CLI to the same rule set.
        FLAGS[1] = {"--v05": "v0.5", "--v06": "v0.6", "--current": "v0.8"}[sys.argv[3]]
        lab = Lab(Path(sys.argv[1]), Path(sys.argv[2]))
        main_flow(lab)
        lab.record("complete", cli=sha(lab.cli.read_bytes()), rules=FLAGS[1])
        sys.exit(0)
    lab=Lab(Path(sys.argv[1]),Path(sys.argv[2]))
    baseline,approvals=main_flow(lab)
    mutations(lab,baseline,approvals)
    variants(lab,baseline,approvals,pair,expect)
    ffi(lab,pair,stale)
    lab.record('complete',cli=sha(lab.cli.read_bytes()))
