"""Mutation pairs for developer review. No locked or generated holdout inputs."""
from lab import DEBIT, QUOTE, T, V
from projection import project


def variants(x,doc,grants,pair,expect):
    base={k:r['evidence'] for k,r in doc['roots'].items()}
    bad=base|{QUOTE:'unknown'}
    pricing=x.app/'src/pricing.rs'
    src=pricing.read_text()
    head='#[core_contracts::contract(no_alloc, no_panic)]\n'
    for label,expr,state,why in [
        ('external','rates::levy(amount)','unknown','UNMODELED_EXTERNAL'),
        ('panic','rates::basis(amount) + u32::MAX','violation','PANIC'),
        ('alloc','{ let _n = rates::basis(amount); let _b = Box::new(1u32); 0 }','violation','ALLOC'),
        ('dead','if false { rates::basis(amount) } else { amount }',V,None),
        ('branch','if amount == 0 { 0 } else { rates::basis(amount) }',T,None),
        ('duplicate','{ let _n = rates::basis(amount); rates::basis(amount) }',T,None),
    ]:
        pricing.write_text(src.replace('rates::basis(amount)',expr), newline='\n')
        r=pair(x,label,base|{QUOTE:state},expected=why)
        if label in ('panic','alloc','duplicate'):
            deps=r['roots'][QUOTE]['boundaries']
            assert len(deps)==1 and len(deps[0]['sites'])==(2 if label=='duplicate' else 1)
        if state=='violation':
            assert all(not item.get('available_operations') for item in r['diagnostics'])
    pricing.write_text(src, newline='\n')
    guard='struct Guard;\nimpl Drop for Guard {fn drop(&mut self){let _b=Box::new(2u32);}}\n'
    pricing.write_text(guard+src+'\nfn outer(){let _g=Guard;}\n', newline='\n')
    pair(x,'outer-drop',base)
    pricing.write_text(guard+src.replace('rates::basis(amount)','let _g=Guard; rates::basis(amount)'), newline='\n')
    inner=pair(x,'inner-drop',base|{QUOTE:'violation'},expected='ALLOC')
    issue,=[d for d in inner['diagnostics'] if d['severity']!='warning']
    assert (issue['code'],issue['reason'],issue['severity'])==('ALLOC','EXPLICIT_HEAP_REQUEST','error')
    assert issue['symbol']==QUOTE and not issue.get('available_operations')
    assert issue['path'][:3]==[QUOTE,'invoice_import::pricing::Guard::<Drop>','::std::boxed::Box::new']
    pricing.write_text(src.replace('rates::basis(amount)','let ptr = rates::basis; ptr(amount)'), newline='\n')
    pair(x,'indirect',bad)
    pricing.write_text(src+'\nmacro_rules! generated {()=>{fn hidden(){}}} generated!();\n', newline='\n')
    assert not expect(x,'opaque-expansion',['check'],2,'UNKNOWN')['coverage']['complete']
    pricing.write_text(src+'\nfn outer() {fn inner(){}}\n', newline='\n')
    skipped=pair(x,'block-unrelated',base)
    extra=set(skipped['inventory']['skipped'])-set(doc['inventory']['skipped'])
    assert extra=={'invoice_import::pricing::outer','invoice_import::pricing::<local:0>'}
    assert not [d for d in skipped['diagnostics'] if d['severity']!='warning']
    pricing.write_text(src.replace('rates::basis(amount)','fn inner(){} rates::basis(amount)'), newline='\n')
    affected=pair(x,'block-in-root',bad,expected='BLOCK_ITEM')
    issue,=[d for d in affected['diagnostics'] if d['severity']!='warning']
    assert (issue['symbol'],issue['reason'])==(QUOTE,'BLOCK_ITEM')
    pricing.write_text(src+'\nfn outer() {#[cfg(any())] fn inner(){}}\n', newline='\n')
    opaque=expect(x,'block-opaque',['check'],2,'UNKNOWN')
    assert opaque['coverage']=={'complete':False}
    assert [d['reason'] for d in opaque['diagnostics'] if d['severity']!='warning']==['INCOMPLETE_INVENTORY']
    x.manifest.write_text(x.original.replace('min = 0\nmax','min = 1\nmax'), newline='\n')
    x.install(x.grants())
    pricing.write_text(src.replace('rates::basis(amount)','if amount == 0 { return 0; } rates::basis(amount)'), newline='\n')
    pair(x,'guard-proved',base)
    # Two paths use the same approved leaf. A third crosses a second provider entry.
    second='invoice_import::pricing::other'
    proposal=x.original[x.original.index('[[workspace.metadata.core.trusted_boundary]]'):]
    private=[]
    for label in ('alpha','beta'):
        rate='private.'+label
        secret='detail_'+label
        pricing.write_text(f'''use rates::{{basis as calc, levy as cost}};
fn {secret}(n:u32) -> u32 {{ calc(n) }}
fn middle(n:u32) -> u32 {{ {secret}(n) }}
{head}pub fn quote(amount:u32) -> u32 {{
    if amount == 1 {{ middle(amount) }} else if amount == 2 {{ cost(amount) }} else {{ middle(amount) }}
}}
{head}pub fn other(amount:u32) -> u32 {{ middle(amount) }}
fn skipped_{label}() {{}}
''', newline='\n')
        extra=proposal.replace('pricing.rate.v1',rate).replace('path = "basis"','path = "levy"')
        x.manifest.write_text(x.original.replace(QUOTE+'"',QUOTE+'", "'+second+'"')+'\n'+extra, newline='\n')
        x.install(x.grants())
        entry=pair(x,'multi-'+label,base|{second:T})
        r=entry['roots'][QUOTE]
        assert [b['id'] for b in r['boundaries']]==['pricing.rate.v1',rate]
        first=r['boundaries'][0]['sites']
        assert len(first)==2 and all(len(s['path'])==4 and len(s['callers'])==2 for s in first)
        for cmd,name in [('query',QUOTE),('impact','boundary:pricing.rate.v1'),('impact','boundary:'+rate)]:
            d=expect(x,label+'-'+cmd+'-'+name.split(':')[-1],[cmd,name],0,'FOUND')['result']
            if cmd=='query':
                assert d==r
            else:
                ids={QUOTE} if name.endswith(rate) else {QUOTE,second}
                assert set(d['dependent_roots'])==ids and d['roots'][QUOTE]==r
                if len(ids)==2:
                    assert 'invoice_import::pricing::middle' in d['recheck']
        scope=(frozenset([QUOTE,DEBIT]),frozenset(['pricing.rate.v1']))
        view=project(entry,*scope)
        for invalid in ({k:v for k,v in entry.items() if k!='rules'},entry|{'rules':'v1.0'},entry|{'extra':True}):
            try:
                project(invalid,*scope)
            except ValueError:
                continue
            raise AssertionError('invalid projection input accepted')
        assert b'trusted_boundary' in view and b'"restricted":true' in view
        assert all(k not in view for k in [label.encode(),b'detail_',b'private.',b'skipped_',b'snapshot',b'warning'])
        private.append(view)
        x.install({})
        pair(x,'multi-revoked-'+label,bad|{second:'unknown'})
    assert private[0]==private[1]
    x.record('private-bytes-equal',size=len(private[0]))
    x.manifest.write_text(x.original.replace('rates = {','catalog = {').replace('::rates"','::catalog"'), newline='\n')
    ledger=x.app/'src/ledger.rs'
    before=ledger.read_text()
    ledger.write_text(before.replace('rates::','catalog::'), newline='\n')
    pricing.write_text(src.replace('rates::','catalog::'), newline='\n')
    x.install(x.grants())
    pair(x,'real-alias',base)
    x.manifest.write_text(x.original, newline='\n')
    ledger.write_text(before, newline='\n')
    pricing.write_text(src, newline='\n')
    x.install(grants)
    pair(x,'alias-restored',base)
