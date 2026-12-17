from pathlib import Path as P
import os,json,sys,csv,hashlib,subprocess,shutil,tempfile,time
from setting import LEGACY, RULES
ROOT=P(__file__).resolve().parents[1]
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def load(p):return json.loads(p.read_text())
def save(p,data):
 with p.open('x') as f:json.dump(data,f,ensure_ascii=False,indent=1)
def stage(p,src):
 for x in ['crates/core-contracts','crates/core-spec','.cargo']:shutil.copytree(src/x,p/x)
 (p/'vendor').symlink_to(src/'vendor')
 shutil.copyfile(src/'Cargo.toml',p/'Cargo.toml')
def work(p,src,name='business'):
 stage(p,src)
 d=p/name
 (d/'src').mkdir(parents=True)
 (d/'src/lib.rs').touch()
 (d/'Cargo.toml').write_text('[workspace]\n[package]\nname="'+name+'"\nversion="0.1.0"\nedition="2021"\n[features]\nx=[]\n[dependencies]\ncore-contracts={path="../crates/core-contracts"}\n')
 cargo(d,'generate-lockfile')
 return d
def cargo(d,*args,rc=0):
 r=subprocess.run(['cargo',*args,'--offline'],cwd=d,text=True,capture_output=True,timeout=120)
 if rc is not None:assert r.returncode==rc,r.stderr[-1200:]
 return r
def run(d,b,*args):
 h=sha(b)
 t=time.monotonic()
 r=subprocess.run([b,*args,*RULES,'--json'],cwd=d,capture_output=True,text=True,timeout=120)
 assert h==sha(b)
 j=json.loads(r.stdout)
 assert j['status'] not in ('ERROR',),j
 return dict(binary=h,exit=r.returncode,response=j,ms=round((time.monotonic()-t)*1000,2))
def trial(d,b,row,ops):
 text=row['source']
 path=d/'src/lib.rs'
 path.write_text(text)
 result=run(d,b,'check','--stats')
 diagnostics=result['response']['diagnostics']
 live=[v for v in diagnostics if v['severity']!='warning']
 diag=next((v for v in live if v['symbol']=='business::run'),(live or [{}])[0])
 code=diag.get('code',result['response']['status'])
 result.update(case=row['case'],expected=row['expected'],actual=code,input=sha(path))
 if not ops:
  result['ok']=row['expected']==code and result['exit']=={'PASS':0,'UNKNOWN':2}.get(code,1)
  return result
 choices=diag.get('available_operations')
 ok=code=='MUST_EXIT' and result['exit']==1 and choices==row['expected'] and not any(k in json.dumps(choices) for k in row.get('hidden',[]))
 result.update(actual=choices,verified=[])
 for c in choices or []:
  i=diag['site']['start']
  insert=c['call_path']+'('+','.join(c['arguments'])+');'
  path.write_bytes(text.encode()[:i]+insert.encode()+text.encode()[i:])
  native=cargo(d,'check','--frozen',rc=None)
  fixed=run(d,b,'check','--cold')
  ok=ok and native.returncode==0 and fixed['exit']==0 and diag['site']['kind']==row['kind']
  result['verified'].append(dict(native=native.returncode,proof=fixed))
 path.write_text(text)
 result['ok']=ok
 return result
def suite(src,b,inp,dest,ops):
 data=load(inp)
 h=sha(b)
 dest.mkdir(parents=True,exist_ok=False)
 results=[]
 with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as t:
  d=work(P(t),src)
  for i,row in enumerate(data):
   assert h==sha(b)
   if LEGACY: row = dict(row,expected='UNKNOWN')
   res=trial(d,b,row,ops)
   save(dest/(row['case']+'.json'),res)
   results.append({k:v for k,v in res.items() if k not in ('verified','response')})
   if not res['ok']:print(row['case'],str(res['actual'])[:140],[(x['code'],x['reason']) for x in res['response']['diagnostics'] if x['severity']!='warning'][:4],flush=True)
 save(dest/'rows.json',results)
 print(dest,sum(x['ok'] for x in results),'/',len(data),h)
 assert all(r['ok'] for r in results)
