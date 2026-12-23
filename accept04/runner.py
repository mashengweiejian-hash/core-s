"""One persistent native runner per host, with a hard build/score barrier."""
from common import *
import re,tempfile
from contextlib import contextmanager
py=[sys.executable,'-Bu']
def stage(k,args):
    note('start-'+k)
    t=time.monotonic()
    p=subprocess.run(list(map(str,args)),stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    log=p.stdout.decode('utf8','replace')
    files=re.findall(r'File "[^"]*[/\\]([\w.-]+\.py)", line (\d+)',log)
    lines=[s[:165] for s in log.splitlines() if re.fullmatch(r'(?:test result:|error\[E\d+\]:|error:|AssertionError:|error: test failed|.*?\bpassed\b)[\w .,;:()<>%+\-]*',s) and len(s)<165]
    save(OUT/'steps'/(k+'.json'),dict(command=[str(v).replace(str(LAB),'$LAB').replace(str(ROOT),'$SRC').replace(str(TMP),'$TMP') if j else Path(v).name for j,v in enumerate(args)],seconds=time.monotonic()-t,
         rc=p.returncode,log_sha=sha(p.stdout),frames=files,summary=lines[-14:]))
    note('end-'+k,exit=p.returncode)
    if p.returncode:
        print(k,p.returncode,files[-6:],lines[-5:])
        raise ChildProcessError
def pyjob(k,s,*args):stage(k,[*py,'scripts/'+s+'.py',*args])
def filelist():
    names=subprocess.check_output(['git','ls-files','-z']).decode().split('\0')[:-1]
    return {n:digest(Path(n)) for n in names}
def build():
    import dist
    assert os.environ['CARGO_NET_OFFLINE']=='true' and not os.getenv('CARGO_TARGET_DIR')
    source=filelist()
    assert subprocess.check_output(['git','rev-parse','HEAD','HEAD^{tree}']).decode().split()==[PRODUCT,TREE]
    for p in ROOT.glob('crates/*/Cargo.toml'):
        import tomllib
        pkg=tomllib.loads(p.read_text())['package']
        assert pkg['version']=='0.3.0' and pkg['publish'] is False
    assert len(list(ROOT.glob('crates/*/Cargo.toml')))==5
    save(OUT/'product.json',source)
    pyjob('G0-base','v04/freeze',LAB/'g')
    baseline=read(LAB/'g/baseline.json')
    save(OUT/'baseline.json',baseline)
    assert baseline['host']['target']==TARGETS[HOST] and baseline['commit']==RELEASE
    pyjob('lint','ci','lint')
    pyjob('install','ci','install')
    os.environ['PATH']=str(NEW.parent)+os.pathsep+os.environ['PATH']
    stage('release',['cargo','install','--locked','--offline','--root',BASE.parent.parent,'--path',LAB/'g/source/crates/cargo-core'])
    pyjob('package','package_check')
    pyjob('registry','v04/m3/registry',LAB/'reg')
    reg=read(LAB/'reg/reports/registry.json')
    assert len(reg)==5 and all(z['local']=='READY' and z['dry_run'] for z in reg.values())
    shutil.copytree(LAB/'reg/reports',OUT/'registry')
    for name in ('sdk','native','slices','top_up'):
        pyjob('pre-'+name,'check_'+name,*(['--evidence',OUT/(name+'.json')] if name in ('top_up','slices') else []))
    assert source==filelist()
    folder=LAB/'dist'
    folder.mkdir()
    out=folder/'bundle'
    pin,meta=dist.bundle(out,NEW,PRODUCT)
    blob,files=dist.verify(out,pin,dist.V)
    assert sha(files[BIN])==digest(NEW)==meta['binary']
    def group(*starts):return sha(encode({k:v for k,v in source.items() if k.startswith(starts)}))
    lock=dict(context=context(),host=HOST,target=TARGETS[HOST],pledge=digest(OUT/'received/pledge.json'),
         pins=pins(),installed=digest(NEW),archive=sha(blob),sums=pin,build=meta,registry=len(reg),
         sdk=group('crates/core-contracts/','crates/core-spec/'),policy=group('crates/core-engine/','crates/cargo-core/','Cargo'),
         filter=source['skills/core-rust/scripts/agent.py'],installer=source['scripts/v04/m3/install.py'],
         judges=group('scripts/','examples/','docs/v0.4/'),source=digest(OUT/'product.json'),
         binstall=digest(client()))
    save(OUT/'receipt.json',lock)
    note('native-lock',pins=lock['pins'],archive=lock['archive'])
def client():return LAB/'client'/('cargo-binstall.exe' if os.name=='nt' else 'cargo-binstall')

def verify(label):
    r=read(OUT/'receipt.json')
    assert r['pins']==pins() and digest(client())==r['binstall']
    assert digest(LAB/'dist/bundle/SHA256SUMS')==r['sums']
    assert filelist()==read(OUT/'product.json')
    for k,v in read(OUT/'source.json')['checked'].items():assert digest(HERE.parent/k)==v
    note('verified-'+label,pins=r['pins'])

def distribute():
    import dist
    r=read(OUT/'receipt.json')
    folder=LAB/'dist'
    out=folder/'bundle'
    pin=r['sums']
    blob,files=dist.verify(out,pin,dist.V)
    assert sha(blob)==r['archive'] and sha(files[BIN])==r['installed']
    home=folder/'empty-home'
    home.mkdir(mode=0o700)
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','LANG')}
    env.update(PATH=str(home),HOME=str(home),USERPROFILE=str(home),CARGO_HOME=str(home))
    dest=folder/'ordinary'
    t=time.monotonic()
    subprocess.run([sys.executable,'-I',dist.HERE/'install.py','install','--from-dir',out,'--manifest-sha256',pin,'--version',dist.V,'--dest',dest],check=True,env=env,cwd=home)
    seconds=time.monotonic()-t
    assert digest(dest/BIN)==r['installed']
    subprocess.run([dest/BIN,'--version'],check=True,env=env,cwd=home)
    assert not list(home.iterdir())
    other,url,requests=dist.mirror(folder,client(),out,pin)
    for path in (dest,other):
        assert digest(path/BIN)==r['installed']
        dist.exercise(path,dict(os.environ))
        assert digest(path/BIN)==r['installed']
    save(folder/'receipt.json',dict(pin=pin,build=r['build'],url=url,requests=requests,install_s=seconds,compiler_installs=0,global_config_writes=0))
    pyjob('installer','v04/m3/negative',folder)

def checks():
    for name in ('rules','m2a','m2b','m2c','m3'):pyjob('check-'+name,'check_'+name)
    pyjob('demos','ci','demos')
    for name in ('stats_protocol','arithmetic','redirect','validate'):
        pyjob(name,'v04/'+name,*([] if name=='arithmetic' else [LAB/name,NEW.parent]))
    for name,rule in [('default','v0.3'),('new','v0.4')]:
        pyjob('history102-'+name,'v04/public',LAB/name,NEW,rule)
    if os.name!='nt':
        pyjob('ledger','v04/test_history')
        for tag,repo,cli in [('released',LAB/'g/source',BASE),('actual',ROOT,NEW)]:
            rules=['v0.1','v0.2','v0.3']+(['v0.4'] if tag=='actual' else [])
            pyjob('history-'+tag,'v04/history',LAB/'g',repo,cli,tag,*rules)
def extras():
    pyjob('invoice','v04/mixed/accept',LAB/'invoice',NEW)
    for name in ('pairs','causes','views','broker','clean_preview','preview_binding','duplicate_keys','replay_coverage','replay_receipt','receipt_binding','frame_eof'):
        pyjob(name,'v04/m3/'+name,LAB/name,NEW,*(['soft'] if name=='views' else []))
def cost():
    if HOST=='macOS':
        assert os.environ.get('MAC_DEV_QUEUE')=='1'
        note('mac-g5-admission')
        (OUT/'await-g5').touch(exist_ok=False)
        until=time.monotonic()+1200
        while not (OUT/'g5-ready.json').is_file():
            if time.monotonic()>until:raise TimeoutError('host occupied')
            time.sleep(0.2)
        gate=read(OUT/'g5-ready.json')
        assert gate['external']==gate['waiting']==0 and gate['running']==1
        note('mac-g5-admitted',**{'ready':gate['utc']})
    stage('bench', [*py, '../controller/scripts/v04/bench.py', LAB/'bench', BASE.parent, NEW.parent])
    stage('mixed-timing',[*py,HERE/'timing.py'])
def run():
    assert __debug__ and os.environ['CARGO_NET_OFFLINE']=='true'
    if sys.argv[1]=='pre':
        build()
        return
    assert Path(shutil.which('cargo-core')).samefile(NEW)
    for label,fn in [('distribution',distribute),('sites',lambda: stage('sites',[*py,HERE/'cases.py'])),
                     ('G2',checks),('coverage',extras),('G5',cost)]:
        verify('start-'+label)
        try:fn()
        finally:verify('end-'+label)
    note('complete')
if __name__=='__main__':
    try:run()
    except Exception as e:fail(e)
