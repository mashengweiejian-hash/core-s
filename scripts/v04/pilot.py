"""G0/M1 public pilot, inside a private temporary directory. Do not ship the measuring CLI."""
from pathlib import Path
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time

from transfer import probe, manifest, sha, crate

HERE=Path(__file__).resolve().parent
EXE=".exe" if os.name=="nt" else ""
BASE=Path(sys.argv[1]).resolve()
WORK=Path(sys.argv[2]).resolve()
OUT=WORK/'report'
sys.path.insert(0,str(BASE/'scripts'))
from check_m3 import OPEN, LEAK, SAFE

def install():
    WORK.mkdir(mode=0o700)
    OUT.mkdir()
    assert os.environ["CARGO_NET_OFFLINE"]=="true"
    # Keep the released baseline and a separately identified timing harness.
    shadow=WORK/'instrumented'
    shutil.copytree(BASE,shadow,ignore=shutil.ignore_patterns('.git','target'))
    root=shadow/'crates/cargo-core/src'
    shutil.copyfile(HERE/'measure.rs',root/'measure.rs')
    def change(name,anchor,insert):
        p=root/name
        src=p.read_text()
        assert src.count(anchor)==1,anchor
        p.write_text(src.replace(anchor,insert))
    change('main.rs','mod preview;','mod preview;\nmod measure;')
    def before(anchor,label,body=''):
        change('preview.rs',anchor,
               f'crate::measure::stamp(clock, "{label}");\n{body}let clock=Instant::now();\n        '+anchor)
    change('preview.rs','let p = self.original;','let clock=Instant::now();\n        let p = self.original;')
    before('let q = shadow.rebind(p, &o)?;','stage')
    change('preview.rs','let snap = q.snapshot(self.tools).ok()?;', '''let snap = q.snapshot(self.tools).ok()?;
        crate::measure::stamp(clock,"bind");
        let clock=Instant::now();
        crate::measure::hydrate(o.preview_target.as_ref()?);
        crate::measure::stamp(clock,"copy");
        let clock=Instant::now();''')
    before('let requirement = if o.agent_v2','cargo')
    before('let verdict = self.behavior','l1')
    before('let now = shadow.rebind','l2')
    before('(now.id == snap.id','rebind','drop(shadow);\n')
    # The same timers also observe the two independent control executions.
    change('preview/shadow.rs','let _ = fs::remove_dir_all(&self.0);','''let t=std::time::Instant::now();
        let _ = fs::remove_dir_all(&self.0);
        crate::measure::stamp(t,"destroy");''')
    change('build.rs','let Some(u) = p.units.get(id) else {','''if o.preview_target.is_some() {
                    eprintln!("UNIT {} {}",event["target"]["name"],event["fresh"]);
                }
                let Some(u) = p.units.get(id) else {''')
    for name,root in [('release',BASE),('timed',shadow)]:
        subprocess.run(['cargo','install','--offline','--locked','--root',str(WORK/name),
                        '--path','crates/cargo-core'],cwd=root,check=True)
    (WORK/'observer').mkdir()
    subprocess.run(['rustc','--edition=2021',HERE/'rustc_observer.rs','-o',WORK/'observer'/('rustc'+EXE)],check=True)
    receipt={'system':platform.system(),'machine':platform.machine(),'cpus':os.cpu_count(),
        'toolchain':subprocess.check_output(['rustc','-vV']).decode(),
        'cargo':subprocess.check_output(['cargo','-Vv']).decode(),
        'images':{r:sha(WORK/r/'bin'/('cargo-core'+EXE)) for r in ['release','timed']}}
    (OUT/'host.json').write_text(json.dumps(receipt))
    print('PILOT',receipt,flush=True)

def execute():
    home=WORK/'site'
    probe(home,BASE,WORK/'observer'/('rustc'+EXE))
    # identity and file digests bind the read-only private copy to the observer.
    roster=manifest(home/'seed-out')
    (home/'inventory').write_text(json.dumps(roster))
    pin=sha(home/'inventory')
    print("template",len(roster),pin,flush=True)
    observer=dict(RUSTC=str(WORK/'observer'/('rustc'+EXE)),M1_COMPILER=shutil.which('rustc'),M1_LOG=str(home/'trace'))
    data=OPEN+OPEN[OPEN.index('#[core_contracts::contract(no_alloc'):].replace('fn pay','fn remit')
    work=home/'examples'/'measure'
    crate(work,'meter',home/'crates',OPEN+LEAK)
    verdicts={}
    def attempt(role,k,phase):
        image='release' if role=='release' else 'timed'
        env=dict(os.environ,PATH=str(WORK/image/'bin')+os.pathsep+os.environ['PATH'],
                 CARGO_TARGET_DIR=str(home/'normal'),**observer)
        if role=='fast':
            env.update(M1_SOURCE=str(home), M1_PIN=pin)
        (home/'trace').write_bytes(b'')
        start=time.perf_counter()
        r=subprocess.run(['cargo','core','check','--schema','core.agent.v2','--rules','v0.3','--json','--stats'],
                         env=env,cwd=work,timeout=300,capture_output=True)
        ms=round(1000*(time.perf_counter()-start),2)
        d=json.loads(r.stdout)
        assert r.returncode==1 and d['status']=='REJECT',d['diagnostics'][0].get('reason')
        e,=[e for e in d['diagnostics'] if e['severity']!='warning']
        assert e['code']=='MUST_EXIT' and e['operations_status']=='complete'
        assert len(e['available_operations'])==k and d['cache']['advice']['cargo_checks']==k
        assert verdicts.setdefault(k,e['available_operations'])==e['available_operations']
        stages={}
        units=[]
        for line in r.stderr.decode(errors='replace').splitlines():
            if line.startswith('M1 '):
                _,name,v=line.split()
                stages[name]=stages.get(name,0)+int(v)/1000
            if line.startswith('UNIT '):
                units.append(line.split()[1:])
        compiler=[x.split()[1] for x in (home/'trace').read_text().splitlines()]
        row=dict(k=k,role=role,phase=phase,ms=ms,stages=stages,units=units,rustc=compiler,
                 stats=d['cache']['advice'],verdict=e['available_operations'])
        with (OUT/'pilot.jsonl').open('a') as f:print(json.dumps(row),file=f)
        print(role,k,phase,ms,'ms',len(compiler),'rustc',flush=True)
        if role=='fast':
            assert compiler.count('meter')==k and all(x in ('meter','___') for x in compiler),compiler
            assert all(fresh==('false' if name=='"meter"' else 'true') for name,fresh in units)
            assert len(units)>=k*7
        return ms
    qualified = []
    for count in [1,2]:
        (work/'src/lib.rs').write_text((OPEN if count==1 else data)+LEAK)
        attempt('release',count,'prime')
        attempt('timed',count,'split')
        attempt('fast',count,'prime')
        med={'release':[],'fast':[]}
        for i in range(9):
            for key in (['fast','release'] if (i+count)%2 else ['release','fast']):
                med[key].append(attempt(key,count,i))
        a,b=map(statistics.median,med.values())
        print("MEDIAN",count,a,b,1-b/a,flush=True)
        qualified.append(b <= a * 0.5 and b <= (2000 if count == 1 else 3200))
    assert all(sha(home/'pool'/p)==h for _,p,h,_ in roster)
    assert all(qualified), "HOLD: pilot budget"
    print("PILOT PASS",flush=True)

if __name__=="__main__":
    install()
    execute()
