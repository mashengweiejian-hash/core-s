"""M1 public controls. No flags select or generate private tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from bench import EXE, HERE, ROOT, SCENES, environment, setup
from transfer import crate
from watch import Watch, calibrate


class Site:
    def __init__(self, root, prefix):
        self.root = root
        self.cli = prefix/('cargo-core'+EXE)
        self.home = root/'owner'
        self.work = root/'examples/measure'
        self.target = root/'regular'
        self.lib = self.work/'src/lib.rs'
        self.packs = self.home/'.core-s-material-v1'
        self.pins = self.home/'.core-s-pins-v1'
        self.trace = root/'units'
        self.rows = root/'report/events.jsonl'
        compiler = setup(root)
        self.env = environment(root,self.home,self.target,prefix,compiler)
        for name in ('core-contracts','core-spec'):
            shutil.copytree(ROOT/'crates'/name,root/'crates'/name,ignore=shutil.ignore_patterns('target'))
        crate(self.work,'meter',root/'crates',SCENES['pass'][0])
        self.manifest = self.work/'Cargo.toml'
        with self.manifest.open('a') as out:
            print('\n[features]\nnew=[]',file=out)

    def set(self, name):
        self.lib.write_text(SCENES[name][0])

    def run(self, label, *args, extra=None, rc=1, rule='v0.4', view=True, watch=False):
        env = self.env | (extra or {})
        flags = ['--schema','core.agent.v2'] if view else []
        cmd = [self.cli,'check','--rules',rule,'--json','--stats','--preview-stats',*flags,*args]
        self.trace.write_bytes(b'')
        observers = []
        if watch:
            observers.append(Watch(self.work))
        proc = subprocess.Popen(cmd, cwd=self.work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if watch:
            barrier = Path(env['BARRIER'])
            start = time.monotonic()
            while not (barrier/'arrived').is_file():
                assert proc.poll() is None and time.monotonic()-start < 120, label
                time.sleep(.005)
            observers.append(Watch(self.target))
            if self.packs.exists() and any(self.packs.iterdir()):
                observers.extend([Watch(self.packs), Watch(self.pins)])
            (barrier/'ack').touch()
            # Stop the target witness just before the final *original* Cargo
            # metadata bind. The ordinary check writes .rustc_info.json there,
            # with and without advice. No filename or event is ignored.
            while not (barrier/'done').is_file():
                assert proc.poll() is None and time.monotonic()-start < 210, label
                time.sleep(.005)
            for idx,witness in enumerate(observers[1:],1):
                changed=witness.changed()
                witness.close()
                assert not changed,(label,'unexpected write during preview',idx)
            (barrier/'allow').touch()
        raw,_ = proc.communicate(timeout=300)
        for witness in observers[:1]:
            changed=witness.changed()
            witness.close()
            assert not changed, (label,'unexpected file event')
        doc=json.loads(raw)
        errors=[e for e in doc['diagnostics'] if e['severity']!='warning']
        assert proc.returncode==rc,(label,proc.returncode,[e['reason'] for e in errors])
        stats=doc['preview_cache']
        if rc==2:
            expected={'sdk':'MACRO_CONTENT_MISMATCH',
                      'wrapper':'UNVERIFIED_COMPILER_CONFIG'}[label.split()[0]]
            assert doc['status']=='UNKNOWN' and [e['reason'] for e in errors]==[expected]
            assert stats==[] and not list(self.work.parent.glob('.core-preview-*'))
            assert doc['cache'] is None
        else:
            assert 'preview_cache' not in doc['cache'] and 'reused' in doc['cache']
        units=[row.split()[1] for row in self.trace.read_text().splitlines()]
        if rc==2:
            assert set(units)<={'___'}
        summary = dict(label=label,reasons=[e['reason'] for e in errors],rc=proc.returncode, status=doc['status'],
                       code=[e['code'] for e in errors], operations=[e.get('available_operations') for e in errors],
                       units=units, measured=stats, observers=len(observers))
        with self.rows.open('a') as out:
            print(json.dumps(summary),file=out)
        print(label, summary['status'], summary['code'], [r['source'] for r in stats],flush=True)
        assert not list(self.work.parent.glob('.core-preview-*'))
        return (summary['status'],errors),stats,units

    def isolation(self):
        calibrate(self.root)
        proxy=self.root/('observer'+EXE)
        subprocess.run(['rustc','--edition=2021',HERE/'cargo_observer.rs','-o',proxy],check=True)
        barrier=self.root/'barrier'
        barrier.mkdir()
        (barrier/'ack').touch()
        (barrier/'allow').touch()
        self.env.update(BARRIER=str(barrier),BASE_CARGO=shutil.which('cargo'),CARGO=str(proxy))
        self.run('PASS',rc=0)
        _,stats,units=self.run('PASS hot',rc=0)
        assert not stats and set(units)<={'___'} and not self.packs.exists()
        self.set('empty')
        self.run('no operation')
        self.set('two')
        self.run('disabled','--no-suggestions')
        assert not self.packs.exists()
        ref,stats,_=self.run('off','--preview-cache','off','--cold')
        assert all(s['source']=='disabled' and not s['fresh'] for s in stats) and not self.packs.exists()
        initial,stats,_=self.run('build','--cold')
        assert initial==ref and [s['source'] for s in stats]==['built','hit']
        for view in (True,False):
            (barrier/'allow').unlink()
            (barrier/'done').unlink()
            (barrier/'ack').unlink()
            (barrier/'arrived').unlink()
            answer,stats,units=self.run(f'watched v{1+view}','--cold',view=view,watch=True)
            assert len(stats)==2 and all(s['source']=='hit' and s['business']==1 and s['fresh']==8 for s in stats)
            assert all(u in ('meter','___') for u in units)
            if view:
                assert answer==ref
        self.env.pop('CARGO')
        self.env.pop('BASE_CARGO')
        self.env.pop('BARRIER')

    def compare(self, name, args, env, rc):
        a,stats,_=self.run(name,*args,extra=env,rc=rc)
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            b,off,_=self.run(name+' cold',*args,'--preview-cache','off','--cold',
                         extra=dict(env,CARGO_TARGET_DIR=str(Path(tmp)/'fresh')),rc=rc)
        assert len(stats)==len(off)==int(rc==1)
        assert a==b and all(s['source']=='disabled' for s in off)
        return [s['source'] for s in stats]

    def variants(self):
        self.set('one')
        cargo=self.root/'registry-copy'
        shutil.copytree(Path(self.env['CARGO_HOME'])/'registry',cargo/'registry')
        self.env['CARGO_HOME']=str(cargo)
        dep,=(cargo/'registry/src').glob('*/unicode-ident-1.0.27/src/lib.rs')
        dep.chmod(0o600)
        sdk=self.root/'crates/core-spec/src/lib.rs'
        host=next(x.split()[1] for x in subprocess.check_output(['rustc','-vV'],text=True).splitlines()
                  if x.startswith('host:'))
        alias=self.root/'compiler'/('rustc'+EXE)
        alias.parent.mkdir()
        shutil.copyfile(self.env['RUSTC'],alias)
        alias.chmod(0o700)
        driver=self.root/'forward'/('cargo'+EXE)
        driver.parent.mkdir()
        shutil.copyfile(self.root/('observer'+EXE),driver)
        driver.chmod(0o700)
        self.run('origin')
        # A changed driver identity is not a claim about a second toolchain installation.
        for name, file, args, env, rc in [
            ('dependency',dep,[],{},1),
            ('lock',self.work/'Cargo.lock',[],{},1),
            ('sdk',sdk,[],{},2),
            ('feature',None,['--features','new'],{},1),
            ('cfg',None,[],{'RUSTFLAGS':'--cfg m1flag'},1),
            ('profile',None,['--release'],{},1),
            ('compiler',None,[],{'RUSTC':str(alias)},1),
            ('wrapper',None,[],{'RUSTC_WORKSPACE_WRAPPER':str(self.root/'forward'/('cargo'+EXE))},2),
            ('target',None,['--target',host],{},1),
            ('environment',None,[],{'CARGO_INCREMENTAL':'0'},1)]:
            if file:
                original=file.read_bytes()
                file.write_bytes(original+b'\n')
            try:
                state=self.compare(name,args,env,rc)
                assert 'hit' not in state
            finally:
                if file:
                    file.write_bytes(original)
            self.compare(name+' restore',[],{},1)
            self.check_inventory()

    def flips(self):
        for i in range(50):
            self.set('one' if i%2 else 'two')
            _,rows,_=self.run(f'flip {i}')
            assert len(rows)==(1 if i%2 else 2)
            assert all(r['business']==1 and r['fresh']==8 for r in rows)
            self.check_inventory()

    def check_inventory(self):
        assert not (self.pins/'pending').exists()
        names={p.name for p in self.packs.iterdir()}
        assert len(names)<=2
        assert {p.name for p in self.pins.iterdir()}==names|{'lease'}
        assert sum(p.stat().st_size for parent in [self.pins,self.packs] for p in parent.iterdir()) <= 1<<30
        assert not list(self.work.parent.glob('.core-preview-*'))

    def taint(self):
        self.set('one')
        ref,_,_=self.run('pre-taint')
        for p in self.packs.iterdir():
            p.chmod(0o600)
            raw=p.read_bytes()
            p.write_bytes(bytes([raw[0]^1])+raw[1:])
            p.chmod(0o400)
        result,stats,_=self.run('tampered')
        assert result==ref and len(stats)==1 and stats[0]['source']=='unavailable' and stats[0]['fresh']==0


if __name__=='__main__':
    site=Site(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
    site.isolation()
    site.variants()
    site.flips()
    site.taint()
