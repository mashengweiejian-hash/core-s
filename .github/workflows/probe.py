"""Public two-case timing experiment. Generate a disposable harness, never edit the checkout."""
from pathlib import Path as P
import sys, json, subprocess as sp, os, hashlib, tarfile, zipfile, tempfile, time, shutil, platform, statistics
import types
ROOT=P.cwd()
BASE='82aed1aca1b73c5eadbb21f2494c3e9d85799fb4'
HOST=platform.system()
EXE='cargo-core'+('.exe' if HOST=='Windows' else '')
# Release checksums pin the unmodified executable as the external control.
PINS={
'Darwin':('aarch64-apple-darwin.tar.gz','2efd9333a3ec29d046ecdbb2f9decc2a91144ad621ad6e00d44cfe73043edb47','c4da3799a89d7e61830fe0f2cc8165dd50beae7c5d94b3b9c7413ae891829da2'),
'Linux':('x86_64-unknown-linux-gnu.tar.gz','06a1bb7f536ce934b8b60fd4beff776b1d642e692219379d5c1543556c3230d4','506ff27083e2fa0dbd266935337f6672e85534c3114d6b9e928dd34e2682c1e3'),
'Windows':('x86_64-pc-windows-msvc.zip','3b09f115f9fbec37750236d67b5f0044b4312c03e5b2fa1fca7a1339696e118f','a423b3082c30b35df046e9c9816e21630d555d10085a51e608fe5a49a9789248')}
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def output(*args):return sp.check_output(args,text=True).strip()
def stock(tmp):
 name,archive,exe=PINS[HOST]
 name='cargo-core-v0.6.0-'+name
 if HOST=='Darwin':path=P(os.environ['M0_ASSETS'])/name
 else:
  path=tmp/name
  sp.run(['curl.exe' if HOST=='Windows' else 'curl','-fsSL','--retry','2','--output',path,
          'https://github.com/mashengweiejian-hash/core-s/releases/download/v0.6.0/'+name],check=True)
 assert sha(path)==archive
 if HOST=='Windows':
  with zipfile.ZipFile(path) as z:
   k,=[k for k in z.namelist() if P(k).name==EXE]; raw=z.read(k)
 else:
  with tarfile.open(path) as z:
   k,=[k for k in z.getmembers() if P(k.name).name==EXE]; raw=z.extractfile(k).read()
 assert hashlib.sha256(raw).hexdigest()==exe
 dst=tmp/'published'/EXE; dst.parent.mkdir(); dst.write_bytes(raw);dst.chmod(0o700)
 return dst

TIMERS=r"""
pub mod m0 {
    use std::{cell::RefCell, time::Instant};
    thread_local! {
        static EVENTS:RefCell<Vec<(&'static str,Instant,bool)>> = const {RefCell::new(Vec::new())};
    }
    pub struct Mark(&'static str);
    pub fn start(name:&'static str)->Mark {
        EVENTS.with(|v| v.borrow_mut().push((name,Instant::now(),true)));
        Mark(name)
    }
    impl Drop for Mark {
        fn drop(&mut self) {
            EVENTS.with(|v| v.borrow_mut().push((self.0,Instant::now(),false)));
        }
    }
    pub fn finish() {
        EVENTS.with(|v| {
            let mut b=v.borrow_mut();
            let mut stack:Vec<&'static str>=vec![];
            let mut last=b[0].1;
            let mut totals=std::collections::BTreeMap::new();
            for (key,t,enter) in b.drain(..) {
                if let Some(&k)=stack.last() {
                    totals.entry(k).or_insert([0u64;2])[0]+=(t-last).as_nanos() as u64;
                }
                last=t;
                if enter {stack.push(key);totals.entry(key).or_default()[1]+=1;}
                else {assert_eq!(stack.pop(),Some(key));}
            }
            assert!(stack.is_empty());
            println!("{}",serde_json::to_string(&totals).unwrap());
        });
    }
}
"""
LOOP=r"""
    use std::io::Write;
    let resident=std::env::var_os("M0_PUBLIC_LOOP").is_some();
    loop {
        if resident {
            let mut token=String::new();
            if std::io::stdin().read_line(&mut token).unwrap()==0 {return ExitCode::SUCCESS;}
            assert_eq!(token.trim(),"check");
        }
        let scope=core_engine::m0::start("other");
        let rc=m0_one();
        drop(scope);
        core_engine::m0::finish();
        std::io::stdout().flush().unwrap();
        if !resident || rc!=ExitCode::SUCCESS {return rc;}
    }
}
fn m0_one()->ExitCode {
"""
def once(s,a,b):
 assert s.count(a)==1,a
 return s.replace(a,b)
def generate(name,s):
 eng=name.startswith('crates/core-engine/')
 pre='crate::m0::' if eng else 'core_engine::m0::'
 def mark(label):return 'let _m0_'+label+'='+pre+'start("'+label+'");'
 def span(func,k):
  nonlocal s
  anchor='fn '+func+'('
  assert s.count(anchor)==1,anchor
  pos=s.index('{',s.index(anchor))+1
  s=s[:pos]+mark(k)+s[pos:]
 def wrap(expr,k,n=1):
  nonlocal s
  assert s.count(expr)==n,(name,expr)
  s=s.replace(expr,'({'+mark(k)+expr+'})')
 if name=='crates/core-engine/src/lib.rs':
  span('check_with_operations','binding')
  s+='\n'+TIMERS
 elif name=='crates/core-engine/src/index.rs':
  wrap('std::fs::read_to_string(src)','read')
  wrap('syn::parse_file(&source)','parse')
 elif name=='crates/core-engine/src/proof.rs':span('certify','proof')
 elif name=='crates/cargo-core/src/main.rs':
  s=once(s,'    native::dispatch();','    native::dispatch();\n'+LOOP)
  s=once(s,'let (mut code, mut body) = job.report.finish',mark('response')+'let (mut code, mut body) = job.report.finish')
 elif name=='crates/cargo-core/src/build.rs':
  span('metadata_json','metadata')
  span('observed','build')
  wrap('crate::timed::output(cmd, o)','cargo_child')
  s=once(s,'start("cargo_child")','start(if args[0]=="check" {"cargo_check"} else {"cargo_metadata"})')
 elif name=='crates/cargo-core/src/project.rs':span('load','workspace')
 elif name=='crates/cargo-core/src/store.rs':
  for func,label in [('open','lease'),('read','cache_read'),('begin','pending_write'),('commit','cache_write')]:span(func,label)
 elif name=='crates/cargo-core/src/snapshot.rs':
  span('detect','toolchain');span('output','tool_child');span('snapshot','snapshot')
  s=once(s,'start("tool_child")','start(match args[0] {"-vV"=>"rustc_version", "--print"=>"rustc_cfg", "-Vv"=>"cargo_version",_=>"tool_child"})')
  wrap('fs::read_to_string(path)','read',2)
  s=once(s,'fs::read(p).map(digest)','({let _reader=core_engine::m0::start(if p.file_name().is_some_and(|n| n=="cargo-core" || n=="cargo-core.exe") {"self_read"} else {"read"});fs::read(p)}).map(digest)')
  wrap('hash_file(&env::current_exe().map_err(|_| Fault("SELF"))?)','self_hash')
 elif name=='crates/cargo-core/src/trust.rs':wrap('fs::read(path)','read')
 elif name=='crates/cargo-core/src/binding.rs':span('validate','binding')
 return s

def instrument(tmp):
 # Only generated files under the per-task temp root receive timing markers.
 work=tmp/'scratch'; work.mkdir()
 changed=[]
 for name in output('git','ls-tree','-r','--name-only',BASE,'--','crates','Cargo.toml','Cargo.lock').splitlines():
  f=ROOT/name
  if '/tests/' in name or '/benches/' in name:continue
  target=work/name;target.parent.mkdir(parents=True,exist_ok=True)
  b=f.read_bytes()
  if name.endswith('.rs'):
   data=generate(name,b.decode()).encode()
   if b!=data:changed.append(name)
  else:data=b
  target.write_bytes(data)
 assert len(changed)==10,changed
 env=dict(os.environ,CARGO_TARGET_DIR=str(tmp/'bin'))
 if HOST!='Darwin':
  sp.run(['cargo','fetch','--locked'],cwd=work,env=env,check=True)
  sp.run(['cargo','fetch','--locked'],cwd=ROOT/'examples/starter',env=env,check=True)
 sp.run(['cargo','build','--release','--frozen','-p','cargo-core'],cwd=work,env=env,check=True)
 return tmp/'bin/release'/EXE

def fixture_module(frozen):
 sys.path.insert(0,str(ROOT/'docs/v0.6/cost'))
 import check as check0
 f=check0.HERE/'short.py'
 code=once(f.read_text(), 'tools["engine"] == "0.5.0"', 'tools["engine"] == "0.6.0"')
 lab=types.ModuleType('local_experiment');lab.__file__=str(f)
 exec(compile(code,str(f),'exec'),lab.__dict__)
 def frozen_bytes(raw):return raw.replace(b'0.6.0"',b'0.5.0"')
 def inputs(name):
  files={k:frozen_bytes(v) if k in ('Cargo.toml','Cargo.lock') else v for k,v in check0.inputs(name).items()}
  assert {k:hashlib.sha256(v).hexdigest() for k,v in files.items()}==frozen['cases'][name]['files']
  return files
 def prep(base,cli):
  env=check0.prepare(base,cli)
  for name,digest in frozen['sdk'].items():
   p=base/name
   if p.name=='Cargo.toml':p.write_bytes(frozen_bytes(p.read_bytes()))
   assert sha(p)==digest
  return env
 lab.inputs=inputs;lab.prepare=prep
 return lab

class Driver:
 def __init__(self):
  self.worker=None
  self.mode='stock'
  self.sample=None
 def run(self,args,**kw):
  mode=self.mode
  if mode=='loop' and self.worker is None:
   self.worker=sp.Popen(args,cwd=kw['cwd'],env=dict(kw['env'],M0_PUBLIC_LOOP='1'),
       stdin=sp.PIPE, stdout=sp.PIPE)
  t=time.perf_counter_ns()
  if mode=='loop':
   w=self.worker
   w.stdin.write(b'check\n');w.stdin.flush()
   answer=w.stdout.readline()
   marks=w.stdout.readline() if answer else b''
   wall=time.perf_counter_ns()-t
   assert answer and marks,'resident exited'
   proc=sp.CompletedProcess(args,0,answer)
  else:
   proc=sp.run(args,**kw)
   wall=time.perf_counter_ns()-t
   if proc.returncode:raise ValueError((mode,'check exit',proc.returncode))
   if mode=='probe':
    answer,marks=proc.stdout.splitlines()
    proc.stdout=answer
  phases={}
  calls={}
  if mode!='stock':
   data=json.loads(marks)
   phases={k:v for k,(v,n) in data.items()}
   calls={k:n for k,(v,n) in data.items()}
   for key,n in dict(cargo_metadata=3,workspace=3,snapshot=2,rustc_version=1,rustc_cfg=1,cargo_version=1,
                     cargo_check=1,parse=1,proof=1,cache_read=1,cache_write=1,response=1).items():
    assert calls.get(key)==n,(key,calls)
   phases['outer']=wall-sum(phases.values())
   assert phases['outer']>=0
  self.sample=dict(mode=mode,ns=wall,timing=phases,counts=calls)
  return proc
 def close(self):
  if self.worker:
   self.worker.stdin.close()
   assert self.worker.wait(15)==0
   assert not self.worker.stdout.read()
   self.worker.stdout.close()
   self.worker=None

def measure(tmp,lab,name,case,official,probe):
 driver=Driver()
 lab.subprocess=driver
 a=lab.Site(tmp/'a',name,case,'B',official,sha(official))
 driver.mode='probe'
 b=lab.Site(tmp/'b',name,case,'B',probe,sha(probe))
 assert {k:v for k,v in a.tools.items() if k!='binary'}=={k:v for k,v in b.tools.items() if k!='binary'}
 driver.mode='loop'
 assert b.check('warm')['snapshot']==b.original
 results=[]
 try:
  for i,order in enumerate(['SPL','LPS','PSL','LSP','SLP','PLS'][::1 if name=='starter' else -1]):
   responses=[]
   for mode in order:
    driver.mode={'P':'probe','S':'stock','L':'loop'}[mode]
    site=a if mode=='S' else b
    site.source.write_bytes(site.changed)
    try:
     checked=site.check('edit')
     observed=driver.sample
    finally:site.source.write_bytes(site.clean)
    site.check('restore')
    responses.append({k:v for k,v in checked.items() if k not in ('ns','snapshot')})
    results.append(dict(**observed,round=i+1,order=order))
   assert responses[0]==responses[1]==responses[2]
   for site in (a,b):
    assert not site.extra_compilations and not site.pools
 finally:driver.close()
 return dict(samples=results,verification=responses[0],checks=a.checks+b.checks,extra_preview_builds=0,pools=0)

def main():
 assert __debug__ and sys.dont_write_bytecode and HOST in PINS
 assert output('git','rev-parse','HEAD^{tree}') and not output('git','diff','--name-only',BASE,'--','crates','examples','scripts','docs','Cargo.toml','Cargo.lock')
 f=ROOT/'docs/v0.6/cost/frozen.json'
 assert sha(f)=='6b4743f9ba8aecdbd7c2bcc3bdd386fcc7b3fa5719c51ce08e43c55590016edc'
 frozen=json.loads(f.read_bytes())
 lab=fixture_module(frozen)
 for k in ('CARGO_TARGET_DIR','RUSTFLAGS','CARGO_ENCODED_RUSTFLAGS','RUSTC_WRAPPER','RUSTC_WORKSPACE_WRAPPER','M0_PUBLIC_LOOP'):
  os.environ.pop(k,None)
 if HOST=='Darwin':
  assert os.environ.get('MAC_DEV_QUEUE')=='1'
  os.environ['TMPDIR']=str(P(os.environ['TMPDIR']).resolve())
  os.environ['RUNNER_TEMP']=os.environ['TMPDIR']
 with tempfile.TemporaryDirectory(prefix='m0-') as work:
  tmp=P(work).resolve()
  if HOST=='Darwin':assert tmp.stat().st_dev==ROOT.stat().st_dev
  baseline=stock(tmp)
  probe=instrument(tmp)
  meta=dict(host=HOST,rustc=output('rustc','-V'),cargo=output('cargo','-V'),base=BASE,
        source=sha(P(__file__)),manifest=sha(f),stock=sha(baseline),probe=sha(probe),cases={})
  for name,case in frozen['cases'].items():
   sub=tmp/name; sub.mkdir()
   data=measure(sub,lab,name,case,baseline,probe)
   meta['cases'][name]=data
   print(HOST,name,data['checks'],{mode:round(statistics.median(s['ns'] for s in data['samples'] if s['mode']==mode)/1e6,3) for mode in ['stock','probe','loop']},flush=True)
  assert sha(probe)==meta['probe'] and sha(baseline)==meta['stock']
  with P(sys.argv[1]).open('x') as out:json.dump(meta,out,sort_keys=True,indent=1)
if __name__=='__main__': main()
