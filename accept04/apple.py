"""Single native Apple Silicon job. No seed material or GitHub runner secrets."""
import hashlib, os, json, platform, shutil, subprocess as sp, sys, tempfile, textwrap, time
from pathlib import Path
env=os.environ
control=Path(__file__).resolve().parents[1]
PROD='6bb27ced4a070754b99300be11153d33775e081f'
CODE=env['GITHUB_SHA']
REF=env['GITHUB_REF']
RUN=env['GITHUB_RUN_ID']
REPO=env['GITHUB_REPOSITORY']
assert __debug__ and platform.machine()=='arm64' and sys.platform=='darwin' and env['MAC_DEV_QUEUE']=='1'
assert RUN.isdigit() and REPO=='mashengweiejian-hash/core-s'
assert REF=='refs/heads/dev/v0.4-m4-6bb27ce-h'
for name in ('CARGO_TARGET_DIR','CARGO_REGISTRY_TOKEN','GH_TOKEN','GITHUB_TOKEN','RUSTC_WRAPPER','RUSTC_WORKSPACE_WRAPPER'):
    env.pop(name,None)
env.update(GH_HOST='github.com',CARGO_BUILD_JOBS=env['MAC_DEV_JOBS'],CARGO_NET_OFFLINE='true',
           PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',RUNNER_OS='macOS',RUNNER_ARCH='ARM64',M4_ROLE='apple')
def read(*a):
    return sp.check_output(a,text=True,errors='replace',stderr=sp.DEVNULL).strip()
def cmd(*a):sp.run(a,check=True)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def git(*a):return read('git',*a)
assert git('-C',control,'rev-parse','HEAD')==CODE and not git('-C',control,'status','--porcelain')
assert env['RUSTUP_TOOLCHAIN'].startswith('stable')
assert all(Path(shutil.which(c)).resolve().name=='rustup' for c in ('cargo','rustc'))
assert any((Path(p)/'libLLVM.dylib').exists() for p in env['DYLD_FALLBACK_LIBRARY_PATH'].split(':'))
root=Path(tempfile.mkdtemp(prefix='m4.',suffix='.noindex',dir=env['TMPDIR'])).resolve()
assert not str(root).startswith('/Volumes/') and root.stat().st_dev==(Path.home()/'Developer').stat().st_dev
evidence=Path(env['M4_DEST'])
evidence.mkdir(mode=0o700)
lab=root/'m4'
out=root/'evidence'
temp=root/'t'
temp.mkdir()
env.update(RUNNER_TEMP=str(root),TMPDIR=str(temp),M4_LAB=str(lab),GITHUB_ENV=str(root/'environment'),
           GITHUB_PATH=str(root/'path'),CARGO_HOME=str(root/'cr'))
for label,revision in (('controller',CODE),('product',PROD)):
    cmd('git','clone','--quiet','--no-local','--no-checkout',control,root/label)
    cmd('git','-C',root/label,'checkout','--quiet','--detach',revision)
os.chdir(root/'product')
wf=Path('../controller/.github/workflows/m4.yml').read_text()
src=textwrap.dedent(wf.split("<<'PY'\n",1)[1].split("\n          PY\n",1)[0])
exec(compile(src,'native-lineage','exec'),{})
assert sha(control/'accept04/apple.py')==json.loads((out/'source.json').read_bytes())['checked']['accept04/apple.py']
sys.path.insert(0,str(Path('scripts/v04/m3').resolve()))
import serial
from interlock import failed
from peer import stop_once
last=0
def remote():
    global last
    if time.monotonic()-last < 16:return False
    for i in range(3):
        try:
            q=sp.run(['gh','api',f'repos/{REPO}/actions/runs/{RUN}/jobs'],capture_output=True,timeout=15)
            if q.returncode==0:
                jobs=json.loads(q.stdout)['jobs']
                assert all(j['head_sha']==CODE for j in jobs)
                last=time.monotonic()
                return failed(jobs)
        except sp.TimeoutExpired:pass
        time.sleep(2)
    raise RuntimeError('cloud status unavailable')
def host_sample():
    # No command arguments, paths or project names are recorded.
    table={}
    for line in read('/bin/ps','-ax','-o','pid=,ppid=,pcpu=,comm=').splitlines():
        parts=line.split(None,3)
        if len(parts)==4:
            p,q,c,a=parts
            table[int(p)]=(int(q),float(c),Path(a).name)
    if len(table)<3 or os.getpid() not in table:raise RuntimeError('process survey unavailable')
    own={os.getpid()}
    while True:
        children={p for p,(q,c,a) in table.items() if q in own}-own
        if not children:break
        own.update(children)
    compilers=set('rustc cargo clang clang++ ld ld64 swiftc swift-frontend xcodebuild cmake ninja swift-build javac aapt2'.split())
    shared=set('java dart XCBBuildService SourceKitService'.split())
    active=sorted((a,c) for pid,(q,c,a) in table.items() if pid not in own and
                  ((a in compilers and c>=1) or (a in shared and c>=25)))
    with (evidence/'native-watch.jsonl').open('a') as f:
        print(json.dumps(dict(at=time.time(),external=active)),file=f)
    return active

def quiet():
    start=time.monotonic()
    while host_sample():
        if time.monotonic()-start>1200:raise TimeoutError('host occupied')
        if remote():raise InterruptedError('peer stop')
        time.sleep(5)

def batch(seq,steps):
    def monitor():
        external=host_sample()
        # The runner waits here before timing. Only our mac-dev ticket may be active.
        if (out/'await-g5').exists() and not (out/'g5-ready.json').exists() and not external:
            first=read(Path.home()/'.local/bin/mac-dev','status').splitlines()[0]
            if first=='队列 1 项，运行 1，等待 0' and not host_sample():
                tmp=out/'g5-entry.tmp'
                tmp.write_text(json.dumps(dict(utc=time.time(),external=0,running=1,waiting=0)))
                tmp.rename(out/'g5-ready.json')
        return remote()
    serial.dispatch(root/seq,[(label,[sys.executable,'-Bu','../controller/accept04/'+script+'.py',arg])
                              for label,script,arg in steps],Path.cwd(),stopped=monitor)
def dependencies():
    import tomllib
    idx='index.crates.io-1949cf8c6b5b557f'
    src=Path.home()/'.cargo/registry'
    dst=Path(env['CARGO_HOME'])/'registry'
    def copy(name):
        p=dst/name
        p.parent.mkdir(exist_ok=True,parents=True)
        if not p.exists():shutil.copyfile(src/name,p)
        return p
    copy(Path('index')/idx/'config.json')
    for f in [Path('Cargo.lock'),*Path('examples').glob('*/Cargo.lock')]:
        for item in tomllib.loads(f.read_text())['package']:
            if 'checksum' not in item:continue
            n=item['name']
            key=str(len(n)) if len(n)<3 else '3/'+n[0] if len(n)==3 else n[:2]+'/'+n[2:4]
            copy(Path('index')/idx/'.cache'/key/n)
            assert sha(copy(Path('cache')/idx/(n+'-'+item['version']+'.crate')))==item['checksum']
    for name in ('.','examples/starter','examples/queue-demo','examples/file-link','examples/credit'):
        cmd('cargo','fetch','--manifest-path',name+'/Cargo.toml','--frozen','--quiet')
    cmd(sys.executable,'-B','scripts/v04/m3/client.py',lab/'client')
def publish_receipt():
    p=out/'receipt.json'
    r=json.loads(p.read_bytes())
    assert r['context']['controller']==CODE and r['context']['run']==RUN
    assert r['installed']==sha(root/'core-install/bin/cargo-core')==r['pins']['candidate']
    assert r['archive']==sha(next((lab/'dist/bundle').glob('*.tar.gz')))
    assert not any(x in p.read_bytes() for x in (b'/Users/',b'/private/',b'/Volumes/',b'Authorization:',b'ghp_',b'gho_',b'github_pat_'))
    shutil.copytree(lab/'dist/bundle',evidence/'binary-macOS')
    shutil.copy2(p,evidence/'receipt.json')
    tmp=root/'transport'
    cmd('git','clone','-q','--no-local','--no-checkout',control,tmp)
    cmd('git','-C',tmp,'checkout','-q','--detach',CODE)
    name='M4-MAC-RECEIPT.json'
    shutil.copyfile(p,tmp/name)
    cmd('git','-C',tmp,'add','--',name)
    cmd('git','-C',tmp,'commit','-q','-m','Record native ARM64 lock only for run '+RUN)
    assert git('-C',tmp,'diff','--name-status',CODE,'HEAD')=='A\t'+name
    assert git('-C',tmp,'show','HEAD:'+name)==p.read_text().strip()
    assert not remote()
    cmd('git','-C',tmp,'-c','credential.helper=','-c','credential.https://github.com.helper=!/opt/homebrew/bin/gh auth git-credential',
        '-c','push.followTags=false','push','--force-with-lease='+REF+'-mac:',
        'https://github.com/'+REPO+'.git','HEAD:'+REF+'-mac')
    print('APPLE_LOCK',sha(p),git('-C',tmp,'rev-parse','HEAD'),flush=True)
try:
    batch('pledged',[('pledge','barrier','await')])
    quiet()
    dependencies()
    quiet()
    batch('preflight',[('native','runner','pre')])
    env['PATH']=str(root/'core-install/bin')+os.pathsep+env['PATH']
    quiet()
    publish_receipt()
    batch('joining',[('join','barrier','join')])
    quiet()
    batch('exam',[('post','runner','post')])
except BaseException:
    # A failure to contact the peer must not mask the local cause.
    try:stop_once(evidence.parent,RUN,CODE)
    except Exception as err:print('PEER_STOP_ERROR',type(err).__name__,flush=True)
    raise
finally:
    primary=sys.exc_info()[0]
    try:
        for phase in ('pledged','preflight','joining','exam'):
            if (root/phase).exists():shutil.copytree(root/phase,evidence/phase)
        try:cmd(sys.executable,'-Bu','../controller/accept04/collect.py')
        finally:
            sealed=root/'sealed-evidence'
            shutil.copytree(sealed if sealed.is_dir() else out,evidence/'receipt-apple')
    except Exception as err:
        print('COLLECT_ERROR',type(err).__name__,flush=True)
        if primary is None:raise
