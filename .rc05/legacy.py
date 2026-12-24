"""Frozen historical rows only. New explicit rules have a separate ledger."""
from lock import *
from types import SimpleNamespace
import tempfile
sys.path[:0]=[str(R/'scripts/v04'),str(R/'scripts')]
import regress
from history_identity import identities,materials,check_links,tag
from history_expect import projection
from history_replay import check_replay
from freeze import export

def explicit(tmp,exe,raw):
 # Extend only the driver choice list in memory through its run() entry point.
 # One predeclared v0.5 expectation in an ephemeral copy. No legacy files edited.
 original=regress.unpack
 def inputs(path):
  result=original(path)
  file=path/'tests/boundaries.py'
  before=file.read_bytes()
  marker=b'trial("unmodeled macro", 2, "UNSUPPORTED_EXPRESSION"'
  assert before.count(marker)==1
  file.write_bytes(before.replace(marker,b'trial("unmodeled macro", 1, "VECTOR_ALLOCATION"'))
  return result
 regress.unpack=inputs
 with tempfile.TemporaryDirectory(dir=tmp) as d:
  regress.run(Path(d),SimpleNamespace(binary=exe,save=raw,rules='v0.5',part='all'))

def run(work,exe,version):
 assert __debug__ and sys.platform in ('linux','darwin')
 work.mkdir(parents=True)
 files=export(P['baseline'],work/'source','scripts/regression/projects.json')
 store(work/'baseline.json',dict(files=files))
 assert sha(work/'source/scripts/regression/projects.json')==sha(R/'scripts/regression/projects.json')
 export(P['judge'],work/'public','scripts/m4/compare.py','scripts/m4/history.json')
 sys.path.insert(0,str(work/'public/scripts/m4'))
 import compare
 alg='rows' if sys.platform=='darwin' else 'portable'
 rule=version if version in ('v0.1','v0.2','v0.3') else 'v0.3'
 oracle={key:d for d,key in read(work/'public/scripts/m4/history.json')[alg][rule]}
 mat=materials(work)
 ids={v:identities(mat,v) for v in [*P['versions'],'v0.5']}
 assert len({i for g in ids.values() for i in g.values()})==15
 v4patch=read(HERE/'identity.json')[sys.platform]['expected']
 if version in ('v0.4','v0.5'):
  assert len(v4patch)==7 and all(oracle[k]!=v for k,v in v4patch.items())
  oracle.update(v4patch)
 assert len(oracle)==P['versions'].get(version,520)
 store(work/'expected.json',dict(rows=oracle,identities=ids,explicit=P['explicit']))
 raw=work/version
 h=sha(exe)
 with (work/(version+'.log')).open('xb') as log:
  if version=='v0.5':
   cmd=[sys.executable,'-Bu',HERE/'legacy.py','new',work,exe]
  else:
   cmd=[sys.executable,'-Bu','scripts/regress.py','--rules',version,'--binary',exe,'--save',raw]
  sp.run(cmd,stdout=log,stderr=sp.STDOUT,check=True)
 a,b=compare.load(work,version,h)
 actual=a|b
 assert actual.keys()==oracle.keys() and sha(exe)==h
 if version=='v0.5':
  from history_expect import versioned
  # Validate all CE joins, reverse ONLY the 7 independently derived identity
  # fields for comparison with the v0.4 hashes. Do not modify raw evidence.
  check_links(raw,ids[version])
  remap=versioned(actual,ids[version],ids['v0.4'])
 else:remap=actual
 delta=[]
 with (work/'ledger.jsonl').open('xb') as dst:
  for key,value in actual.items():
   normal=projection(compare,remap[key])
   digest=compare.tag(normal)
   expected=oracle[key]
   ok=digest==expected
   if version=='v0.5' and key=='boundaries/16-unmodeled macro':
    diag=normal['diagnostics']
    ok=(normal['exit']==1 and normal['status']=='REJECT' and
        ['core','ALLOC','VECTOR_ALLOCATION'] in diag and
        all(d in [['core','ALLOC','VECTOR_ALLOCATION'],['core','UNKNOWN','INDEX_TYPE']] for d in diag))
   if not ok:delta.append(key)
   dst.write(enc(dict(key=key,rule=version,aux=key in b,raw=compare.tag(projection(compare,value)),
                      expected_v=expected,compared=digest,match=ok,exception=ok and digest!=expected))+b'\n')
 print(version,len(a),len(b),'discrepancies',delta[:10],flush=True)
 assert not delta
 if version=='v0.4':
  links=check_links(raw,ids[version])
  store(work/'links.json',links)
  check_replay(work,exe,raw,links,work/'replays.jsonl')
  assert len((work/'replays.jsonl').read_text().splitlines())==P['replay']
 assert h==sha(exe)
if __name__=='__main__':
 mode,w,e=sys.argv[1:]
 if mode=='new':explicit(Path(w),Path(e),Path(w)/'v0.5')
 else:run(Path(w),Path(e),mode)
