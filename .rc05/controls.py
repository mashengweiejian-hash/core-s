"""Process checks against the locked CLI. A fresh, disposable workspace per control."""
from lock import *
import tempfile
sys.path.insert(0,str(R/'scripts'))
from e2e import Trial
from v04.mixed.lab import Lab

def timing(root,exe):
 t=Trial(root,'starter','v0.5')
 cmd=[exe,'verify',t.symbol,'--rules','v0.5','--seed','7','--json']
 wires=[]
 for flag in ('0','1'):
  r=sp.run(cmd,cwd=t.work,env=dict(t.env,CORE_VERIFY_TIMING=flag),capture_output=True,timeout=300)
  j=json.loads(r.stdout)
  assert r.returncode==0 and j['status']=='BOUNDED_PASS'
  matches=re.findall(rb'core-verify spawn_us=\d+ handshake_us=\d+ responses=\d+ response_us=\d+ max_response_us=\d+ shutdown_us=\d+ failed=None timeout=false total_budget=false',r.stderr)
  assert len(matches)==int(flag)
  print('timing',flag,len(matches),hashlib.sha256(r.stdout).hexdigest(),flush=True)
  wires.append(r.stdout)
 assert wires[0]==wires[1]
def history(root,exe):
 lab=Lab(root/'h',exe)
 j=json.loads(sp.check_output([exe,'diff','--base',P['baseline'],'--head',P['release'],'--rules','v0.5','--json','--manifest-path','examples/starter/Cargo.toml'],env=lab.env,timeout=120))
 assert j['base']['commit']==P['baseline'] and j['head']['commit']==P['release']
 assert j['exit_code']==0 and j['graph_complete'] and not j['incomplete'] and not j['includes_uncommitted']
 row,=j['records']
 assert row['match']=='stable_id' and not row['regressions']
 for k in ('before','after'):
  assert row[k]['entry']=='use_units' and row[k]['evidence']=='verified' and row[k]['behavior']['executed'] is False
 print(P['baseline'],P['release'],'starter',row['match'],'verified retained')
def onboard(root,exe):
 for name in ('core-spec','core-contracts'):
  shutil.copytree(R/'crates'/name,root/name)
 d=root/'app'; (d/'src').mkdir(parents=True)
 m=d/'Cargo.toml'
 m.write_bytes(b"[package]\nname='sample'\nedition='2021'\nversion='1.0.0'\n[dependencies]\n# preserve this")
 (d/'src/lib.rs').write_bytes(b'pub fn inspect(n:u32)->u32 {n}\n')
 def files():return {p.relative_to(d).as_posix():(sha(p) if p.is_file() else '-',p.stat().st_mtime_ns) for p in [d,*d.rglob('*')]}
 def ask(command,*more):
  b=sp.check_output([exe,command,'--rules','v0.5','--json','--sdk',root/'core-contracts',*more],cwd=d,timeout=30)
  j=json.loads(b)
  assert j['schema']=='core.agent.v3' and j['exit_code']==0 and not j['executed'] and j['certified']==0
  return j
 initial=files()
 assert ask('doctor')['status']=='INSPECTED' and files()==initial
 plan=ask('init')
 assert plan['status']=='PREVIEW' and files()==initial
 before=m.read_bytes()
 assert ask('init','--apply','--expect',plan['plan_sha256'])['status']=='APPLIED'
 assert m.read_bytes()==before+plan['patch'].encode() and files()['src/lib.rs']==initial['src/lib.rs']
 after=files()
 assert ask('init','--apply')['status']=='UNCHANGED' and files()==after
 print('no writes on both previews, exact manifest addition, idempotent')
if __name__=='__main__':
 with tempfile.TemporaryDirectory() as td:
  dict(timing=timing,history=history,onboard=onboard)[sys.argv[1]](Path(td).resolve(),Path(sys.argv[2]).resolve())
