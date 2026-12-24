"""One-shot RC lanes. Always bind a sealed executable, never the development binary."""
from lock import *
import time,traceback,signal

lane=sys.argv[1]
seal,exe,work,log=[Path(x).resolve() for x in sys.argv[2:]]
sealed=read(seal)
for k in ('linux','win32','darwin'):verify(sealed['receipts'][k],k)
rc=sealed['receipts'][sys.platform]
assert sha(exe)==rc['binary'] and out('rustc','-vV')==rc['rustc'] and out('cargo','-V')==rc['cargo']
if sys.platform!='darwin':
 assert sealed['run']==os.environ['GITHUB_RUN_ID'] and sealed['controller']==os.environ['GITHUB_SHA']
exe.chmod(0o700)
os.environ.update(PATH=str(exe.parent)+os.pathsep+os.environ['PATH'],CARGO_NET_OFFLINE='true',
                  PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',CARGO_TERM_COLOR='never')
os.environ.pop('CARGO_TARGET_DIR',None)
assert Path(shutil.which('cargo-core')).samefile(exe)
log.mkdir(parents=True,exist_ok=False)
work.mkdir(parents=True,mode=0o700,exist_ok=False)
py=[sys.executable,'-Bu']
m='scripts/v04/m3/'
def step(name,*args):
 assert sha(exe)==rc['binary']
 print('BEGIN',name,flush=True)
 start=time.time()
 with (log/(name+'.log')).open('xb') as fd:
  p=sp.run(args,stdout=fd,stderr=sp.STDOUT)
 digest=sha(exe)
 event=dict(stage=name,start=start,seconds=round(time.time()-start,3),exit=p.returncode,binary=digest,seal=sha(seal),commit=P['product'])
 with (log/'events.jsonl').open('ab') as f:f.write(enc(event)+b'\n')
 print('END',name,event['exit'],event['seconds'],flush=True)
 if p.returncode:raise ChildProcessError(name)
 assert digest==rc['binary']

def evidence(src,dst):
 shutil.copy2(src,log/dst)

def core():
 step('fmt','cargo','fmt','--all','--check')
 step('clippy','cargo','clippy','--workspace','--all-targets','--frozen','--','-D','warnings')
 step('rust','cargo','test','--workspace','--frozen')
 for ext in ('json','md'):evidence(R/('target/capabilities/capabilities.'+ext),'matrix.'+ext)
 step('contracts','cargo','test','--locked','-p','core-engine','--test','contracts')
 for ext in ('json','md'):
  name='capabilities.'+ext
  assert sha(log/('matrix.'+ext))==sha(R/'target/capabilities'/name)==sha(R/'docs/v0.5'/name)
 for test in ['sdk','rules','native']:step(test,*py,'scripts/check_'+test+'.py')
 step('onboard',*py,HERE/'controls.py','onboard',exe)
 step('timing',*py,HERE/'controls.py','timing',exe)
def pilot():
 extra=[]
 if sys.platform!='darwin':
  f=work/'pkg-config-0.3.34.crate'
  step('fetch','curl.exe' if os.name=='nt' else 'curl','--fail','--silent','--show-error','--location','--proto','=https','--output',f,'https://static.crates.io/crates/pkg-config/pkg-config-0.3.34.crate')
  assert sha(f)==P['public_sha']
  extra=['--archive',f]
 step('pilot',*py,'scripts/v05/public.py','--compare-v05','--cli',exe,*extra)
 step('replica',*py,'scripts/v05/public.py','--compare-v05','--cli',exe,*extra,'--only','pilot')
 def parse(name):return [json.loads(s) for s in (log/(name+'.log')).read_bytes().splitlines() if s.startswith(b'{"attempts":')]
 first,=parse('pilot')
 second,=parse('replica')
 assert first==second
 step('diff',*py,'scripts/check_diff.py')
 step('history',*py,HERE/'controls.py','history',exe)
def protocol():
 for name in ('receipt_binding','replay_receipt','broker','views'):
  step(name,*py,m+name+'.py',work/name,exe,*(['soft'] if name=='views' else []))
  if (work/name/'records/events.jsonl').exists():evidence(work/name/'records/events.jsonl',name+'.jsonl')
def package():
 step('packages',*py,'scripts/package_check.py')
 path='cargo-binstall'+('.exe' if os.name=='nt' else '')
 step('client',*py,m+'client.py',work/'client',*([os.environ['LOCAL_CLIENT']] if sys.platform=='darwin' else []))
 step('install',*py,m+'dist.py',work/'dist',exe,work/'client'/path,P['product'])
 evidence(work/'dist/receipt.json','install.json')
 assert read(log/'install.json')['build']['binary']==rc['binary']
 step('rollback',*py,m+'negative.py',work/'dist')
 evidence(work/'dist/negative.json','negative.json')
 assert read(log/'negative.json')['rejected']==28
def examples():
 step('invoice',*py,'scripts/v04/mixed/accept.py',work/'i',exe)
 evidence(work/'i/records/events.jsonl','invoice.jsonl')
 events=[json.loads(s) for s in (log/'invoice.jsonl').read_bytes().splitlines()]
 checks=[r for r in events if 'expected' in r]
 assert len(checks)==161 and events[-1]['case']=='complete' and all(x['expected']==x['actual'] for x in checks)
 step('demos',*py,'scripts/ci.py','demos')
def prior():
 step('reference-style','rustfmt','--edition','2021','--check','scripts/m2b/top_up.rs','scripts/m2c/separator.rs','scripts/m2c/net.rs','scripts/m3/observe.rs')
 for test in ['m2a','m2b','top_up','m2c','slices','m3']:step(test,*py,'scripts/check_'+test+'.py')
def previous():
 for v in ('v0.3','v0.4'):
  step('public-'+v,*py,'scripts/v04/public.py',work/v,exe,v)
  rows,=list((work/v).rglob('decisions.jsonl'))
  evidence(rows,v+'.jsonl')
def legacy():
 v=lane[3:]
 assert sys.platform!='win32' and v in [*P['versions'],'v0.5']
 path=work/'g'
 try:step('history-'+v,*py,HERE/'legacy.py',v,path,exe)
 finally:
  if path.exists():
   for f in path.iterdir():
    if f.suffix in ['.log','.jsonl','.json']:evidence(f,f.name)
def main():
 audit()
 version=out(exe,'--version')
 assert 'cargo-core 0.4.0 (rules v0.4 default' in version,version
 store(log/'start.json',dict(version=version,receipt=rc,seal=sha(seal),time=time.time()))
 jobs=dict(core=core,pilot=pilot,protocol=protocol,package=package,examples=examples,prior=prior,previous=previous)
 (legacy if lane.startswith('g2-') else jobs[lane])()
 assert sha(exe)==rc['binary'] and not out('git','diff','--name-only')
 store(log/'complete.json',dict(lane=lane,binary=sha(exe),seal=sha(seal),time=time.time()))
 print('PASS',lane,flush=True)
if __name__=='__main__':
 try: main()
 except BaseException:
  (log/'failure.txt').write_text(traceback.format_exc(),encoding='utf8')
  print('HOLD',lane,flush=True)
  raise
