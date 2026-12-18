"""Compare each case from two independent installations, including the full diagnostic paths."""
from pathlib import Path
from collections import Counter
import json, csv, hashlib, re, sys, difflib
BASE=Path(__file__).resolve().parent
def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def tag(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
def load(folder,ver,identity):
    p=Path(folder)/ver
    assert 'G2 PASS all '+ver+' '+identity in p.with_suffix(p.suffix+'.log').read_text()
    ids={}
    def tok(m):
        v=m.group(0)
        return ids.setdefault(v, v.split('_')[0]+'@'+str(len(ids)))
    def norm(v,k=None):
        if isinstance(v,str):
            if k in ('binary','binary_sha256'):
                assert v==identity
                return '<cli>'
            if k in ('start','end') and re.match(r'2026-\d\d-\d\dT',v):return '<time>'
            if k=='events':
                v=re.sub(r"(thread 'ledger' )\(\d+\)( panicked)",r"\1(<tid>)\2",v)
                v=re.sub(r"finished in [0-9.]+s", "finished in <time>",v)
            return re.sub(r'(s|ce)_[a-f0-9]{64}',tok,v)
        if isinstance(v,dict):
            return {i:norm(v[i],i) for i in sorted(v) if i!='ms'}
        if isinstance(v,list):
            return [norm(x) for x in v]
        return v
    def read(f):return json.loads((p/(f+'.json')).read_bytes())
    out={}
    def add(group,key,d):
        key=group+'/'+key
        assert key not in out
        out[key]=norm(d)
    for group in ['history','fresh-a','fresh-b','blind-a','blind-b','arithmetic','controls','boundaries','edges','events','differential','agent']:
        for ix,r in enumerate(read(group)):
            k=r.get('case',r.get('test',f"{ix:02}-{r.get('request')}-{r.get('key')}"))
            add(group,f'{ix:02}-{k}',r)
    for k,d in read('four').items():add('four',k,d)
    for group in ['pilot','records','portability']:
        suite=read(group)
        assert suite['sha256']==identity
        for k,d in suite['runs'].items():add(group,k,d)
    for group in ['development','new-families']+([] if ver=='v0.1' else ['ops-dev','ops-new','changes']):
        for f in sorted((p/group).glob('*.json')):
            if f.name=='rows.json':continue
            add(group,f.stem,read(group+'/'+f.stem))
    assert len(out)==(443 if ver=='v0.1' else 515),len(out)
    tx=read('transactions')
    assert len(tx['concurrent'])==6
    more={'transactions':norm(tx),'native':read('pilot')['native']}
    for f in p.glob('ce_*.json'):
        assert f.stem in ids
        more[ids[f.stem]]=norm(json.loads(f.read_bytes()))
    assert len(more)==5
    return out,more

def portable(v):
    # Different rustc versions may render different warning text and
    # secondary labels. Retain real codes, root identities and primary spans.
    if isinstance(v,list):
        return [portable(x) for x in v if not (isinstance(x,dict) and x.get("severity")=="warning")]
    if isinstance(v,dict):
        ignored={"warning_count"}
        if v.get("source")=="rustc":
            ignored.update(("message","secondary"))
        return {k:portable(d) for k,d in v.items() if k not in ignored}
    return v
