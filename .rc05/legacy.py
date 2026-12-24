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
 ids={v:identities(mat,v) for v in P['versions']}
 assert sha(HERE/'v05.json')==P['allowlist_sha256']
 approved=read(HERE/'v05.json')
 assert approved['candidate']==P['approval_source']=='4cc6fde71859bfe06a230f3931ac2abff4f44368' and approved['rule']=='v0.5'
 assert out('git','rev-parse','HEAD')==P['product'] and out('git','rev-parse','HEAD^^^')==P['approval_source']
 assert out('git','rev-parse','HEAD^^')=='e2e436afbd54b3dbd3ac0440034b9f8d480b7a67'
 assert out('git','diff','--name-only','--no-renames',P['approval_source'],'HEAD').splitlines()==['crates/cargo-core/src/build.rs', 'crates/cargo-core/src/diff/git.rs', 'crates/cargo-core/src/diff/mod.rs', 'crates/cargo-core/src/diff/side.rs', 'crates/cargo-core/src/governance.rs', 'crates/cargo-core/src/governance/boundary.rs', 'crates/cargo-core/src/governance/boundary/tests.rs', 'crates/cargo-core/src/l2.rs', 'crates/cargo-core/src/main.rs', 'crates/cargo-core/src/onboarding/manifest.rs', 'crates/cargo-core/src/paths.rs', 'crates/cargo-core/src/paths/tests.rs', 'crates/cargo-core/src/preview/pool.rs', 'crates/cargo-core/src/preview/pool/store.rs', 'crates/cargo-core/src/preview/shadow.rs', 'crates/cargo-core/src/project.rs', 'crates/cargo-core/src/snapshot.rs', 'crates/cargo-core/src/trust.rs', 'crates/cargo-core/tests/onboarding.rs']
 assert all(ids[v]==approved['identities'][v] for v in P['versions'])
 ids['v0.5']=approved['identities']['v0.5']
 assert len({i for g in ids.values() for i in g.values()})==15
 v4patch=read(HERE/'identity.json')[sys.platform]['expected']
 if version in ('v0.4','v0.5'):
  assert len(v4patch)==7 and all(oracle[k]!=v for k,v in v4patch.items())
  oracle.update(v4patch)
 assert len(oracle)==P['versions'].get(version,520)
 changed=set()
 if version=='v0.5':
  rows=approved['platforms'][sys.platform]
  assert rows['v04']==oracle and rows['v05'].keys()==oracle.keys()
  changed={k for k,d in oracle.items() if d!=rows['v05'][k]}
  assert len(changed)==45 and changed==approved['reasons'].keys()
  assert changed.isdisjoint(['boundaries/13-block-wide late use','controls/57-cfg-cleanup.rs'])
  oracle=rows['v05']
 store(work/'expected.json',dict(rows=oracle,identities=ids,explicit=P['explicit']))
 raw=work/version
 h=sha(exe)
 with (work/(version+'.log')).open('xb') as log:
  if version=='v0.5':
   cmd=[sys.executable,'-Bu',HERE/'legacy.py','new',work,exe]
  else:
   cmd=[sys.executable,'-Bu','scripts/regress.py','--rules',version,'--binary',exe,'--save',raw]
  sp.run(cmd,stdout=log,stderr=sp.STDOUT,check=True)
 if version in ('v0.4','v0.5'):
  links=check_links(raw,ids[version])
  store(work/'links.json',links)
 a,b=compare.load(work,version,h)
 actual=a|b
 assert actual.keys()==oracle.keys() and sha(exe)==h
 delta=[]
 with (work/'ledger.jsonl').open('xb') as dst:
  for key,value in actual.items():
   normal=projection(compare,value)
   digest=compare.tag(normal)
   expected=oracle[key]
   ok=digest==expected
   if not ok:delta.append(key)
   dst.write(enc(dict(key=key,rule=version,aux=key in b,raw=compare.tag(projection(compare,value)),
                      expected_v=expected,compared=digest,match=ok,registered=key in changed))+b'\n')
 print(version,len(a),len(b),'discrepancies',delta[:10],flush=True)
 assert not delta
 if version=='v0.4':
  check_replay(work,exe,raw,links,work/'replays.jsonl')
  assert len((work/'replays.jsonl').read_text().splitlines())==P['replay']
 assert h==sha(exe)
if __name__=='__main__':
 mode,w,e=sys.argv[1:]
 if mode=='new':explicit(Path(w),Path(e),Path(w)/'v0.5')
 else:run(Path(w),Path(e),mode)
