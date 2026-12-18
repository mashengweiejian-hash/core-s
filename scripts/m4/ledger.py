import json,hashlib,sys
from collections import Counter
from pathlib import Path
base=Path(__file__).resolve().parent
def load(p):return json.loads(p.read_bytes())
def get(folder):
    results={}
    for ver in ('v0.1','v0.2','v0.3'):
        p=base/folder/ver
        def read(name):return load(p/(name+'.json'))
        def row(d):
            d=d.get('response',d)
            if d['status']=='PASS':return 'PASS'
            return next(v['code'] for v in d['diagnostics'] if v['severity']!='warning')
        def hist(names):return dict(Counter(row(x) for name in names for x in read(name)))
        checks=hist(['controls','arithmetic'])
        pairs=hist(['history','fresh-a','fresh-b','blind-a','blind-b'])
        family=Counter()
        outliers=Counter()
        for fixture in ('development','new-families'):
            plan={d['case']:d for d in load(base.parent/'regression'/(fixture+'.json'))}
            for d in read(fixture+'/rows'):
                spec=plan.pop(d['case'])
                assert d['actual']==('UNKNOWN' if ver=='v0.1' else spec['expected'])
                counts=outliers if spec['expected']=='UNKNOWN' else family
                counts[d['actual']]+=1
            assert not plan
        cache=Counter(d['cold']['status'] for d in read('differential'))
        assert sum(checks.values())==100 and checks['UNKNOWN']==(10 if ver=='v0.1' else 8)
        assert pairs==dict(PASS=36,MUST_EXIT=28,MUST_REPEAT=2,PANIC=6)
        assert family==(dict(UNKNOWN=64) if ver=='v0.1' else dict(PASS=32,PANIC=32))
        assert outliers==dict(UNKNOWN=16) and cache==dict(PASS=38,REJECT=9,UNKNOWN=5)
        assert all(x['cold']==x['incremental'] for x in read('differential'))
        assert len(read('agent'))==25 and len(read('events'))==2
        results[ver]=dict(history=pairs,controls=checks,family=family,limits=outliers,differential=cache,
                         agent=len(read('agent')),events=len(read('events')))
    return results
