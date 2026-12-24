"""Run in the clean product checkout. Nothing in this directory is a product change."""
import hashlib,json,os,sys,subprocess as sp,tomllib,shutil,re
from pathlib import Path
HERE=Path(__file__).resolve().parent
R=Path.cwd().resolve()
def read(p):return json.loads(Path(p).read_bytes())
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def enc(x):return json.dumps(x,sort_keys=True,separators=(',',':')).encode()
def store(f,x):
 f.parent.mkdir(parents=True,exist_ok=True)
 with f.open('xb') as log:log.write(enc(x)+b'\n')
P=read(HERE/'plan.json')
def out(*args):return sp.check_output(args,text=True).strip()
def audit():
 assert __debug__ and out('git','rev-parse','HEAD')==P['product'] and out('git','rev-parse','HEAD^{tree}')==P['tree']
 assert out('git','rev-parse','--is-shallow-repository')=='false'
 assert out('git','rev-parse','v0.3.0^{commit}')==P['baseline']
 assert out('git','rev-parse','v0.4.0^{commit}')==P['release']
 assert out('git','rev-parse',P['judge']+'^{commit}')==P['judge']
 assert not out('git','status','--porcelain') and not out('git','diff',P['baseline'],'HEAD','--','scripts/regression')
 data=read(HERE/'inputs.json')
 for f,digest in data.items():
  ref=HERE/f[6:] if f.startswith('tools/') else R/f
  assert sha(ref)==digest,f
 pkgs=[tomllib.loads(f.read_text())['package'] for f in Path('crates').glob('*/Cargo.toml')]
 assert len(pkgs)==5 and all(p['version']=='0.4.0' and p['publish'] is False for p in pkgs)
 assert 'host: '+P['system'][sys.platform] in out('rustc','-vV')
def build(d):
 audit()
 d.mkdir(mode=0o700,parents=True,exist_ok=False)
 temp=Path(os.environ['RUNNER_TEMP']).resolve()
 log=temp/'cli-path'
 env=dict(os.environ,GITHUB_PATH=str(log),CARGO_NET_OFFLINE='true')
 sp.run([sys.executable,'-Bu','scripts/ci.py','install'],check=True,env=env)
 exe=temp/'core-install/bin'/('cargo-core.exe' if os.name=='nt' else 'cargo-core')
 dest=d/exe.name
 shutil.copy2(exe,dest)
 assert sha(dest)==sha(exe)
 store(d/'receipt.json', dict(host=P['system'][sys.platform],platform=sys.platform,commit=P['product'],tree=P['tree'],
  inputs=sha(HERE/'inputs.json'),binary=sha(dest),rustc=out('rustc','-vV'),cargo=out('cargo','-V')))
 print('FROZEN',sys.platform,sha(dest),flush=True)
def verify(v,k):
 assert v['host']==P['system'][k] and v['platform']==k and v['inputs']==sha(HERE/'inputs.json')
 assert v['commit']==P['product'] and v['tree']==P['tree'] and re.fullmatch('[0-9a-f]{64}',v['binary'])
 assert 'host: '+v['host'] in v['rustc']
def combine(inbox,d):
 receipts={'darwin':read(HERE/'mac.json')}
 for key,folder,exe in [('linux','Linux','cargo-core'),('win32','Windows','cargo-core.exe')]:
  root=inbox/('locked-'+folder)
  receipts[key]=read(root/'receipt.json')
  assert sha(root/exe)==receipts[key]['binary']
 for k,v in receipts.items():verify(v,k)
 assert len({v['binary'] for v in receipts.values()})==3
 store(d/'seal.json',dict(receipts=receipts,run=os.environ['GITHUB_RUN_ID'],controller=os.environ['GITHUB_SHA']))
 print('MERGED_LOCK',sha(d/'seal.json'))
if __name__=='__main__':
 if sys.argv[1]=='build':build(Path(sys.argv[2]).resolve())
 else:combine(*[Path(x).resolve() for x in sys.argv[2:]])
