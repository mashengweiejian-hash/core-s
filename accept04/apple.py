"""Single native Apple Silicon job. No seed material or GitHub runner secrets."""
import hashlib, os, json, platform, shutil, subprocess as sp, sys, tempfile, textwrap, time
from pathlib import Path
env=os.environ
control=Path(__file__).resolve().parents[1]
PROD='6dd99b9fbe7bb56e63f14ad310e79f55ed46533f'
CODE=env['GITHUB_SHA']
REF=env['GITHUB_REF']
RUN=env['GITHUB_RUN_ID']
REPO=env['GITHUB_REPOSITORY']
assert __debug__ and platform.machine()=='arm64' and sys.platform=='darwin' and env['MAC_DEV_QUEUE']=='1'
assert RUN.isdigit() and REPO=='mashengweiejian-hash/core-s'
assert REF=='refs/heads/dev/v0.4-m4-6dd99b9-b'
for name in ('CARGO_TARGET_DIR','CARGO_REGISTRY_TOKEN','GH_TOKEN','GITHUB_TOKEN','RUSTC_WRAPPER','RUSTC_WORKSPACE_WRAPPER'):
    env.pop(name,None)
env.update(GH_HOST='github.com',CARGO_BUILD_JOBS=env['MAC_DEV_JOBS'],CARGO_NET_OFFLINE='true',
           PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',RUNNER_OS='macOS',RUNNER_ARCH='ARM64',M4_ROLE='apple')
def read(*a):
    return sp.check_output(a,text=True,stderr=sp.DEVNULL).strip()
def cmd(*a):sp.run(a,check=True)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def git(*a):return read('git',*a)
assert git('-C',control,'rev-parse','HEAD')==CODE and not git('-C',control,'status','--porcelain')
assert env['RUSTUP_TOOLCHAIN'].startswith('stable')
assert all(Path(shutil.which(c)).resolve().name=='rustup' for c in ('cargo','rustc'))
assert any((Path(p)/'libLLVM.dylib').exists() for p in env['DYLD_FALLBACK_LIBRARY_PATH'].split(':'))
root=Path(tempfile.mkdtemp(prefix='m4.',dir=env['TMPDIR'])).resolve()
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
                return any(j['conclusion'] not in (None,'success') for j in jobs)
        except sp.TimeoutExpired:pass
        time.sleep(2)
    raise RuntimeError('cloud status unavailable')
def batch(seq,steps):
    serial.dispatch(root/seq,[(label,[sys.executable,'-Bu','../controller/accept04/'+script+'.py',arg])
                              for label,script,arg in steps],Path.cwd(),stopped=remote)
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
        'push','https://github.com/'+REPO+'.git','HEAD:'+REF+'-mac')
    print('APPLE_LOCK',sha(p),git('-C',tmp,'rev-parse','HEAD'),flush=True)
try:
    batch('pledged',[('pledge','barrier','await')])
    dependencies()
    batch('preflight',[('native','runner','pre')])
    env['PATH']=str(root/'core-install/bin')+os.pathsep+env['PATH']
    publish_receipt()
    batch('exam',[('join','barrier','join'),('post','runner','post')])
finally:
    for phase in ('pledged','preflight','exam'):
        if (root/phase).exists():shutil.copytree(root/phase,evidence/phase)
    try:cmd(sys.executable,'-Bu','../controller/accept04/collect.py')
    finally:shutil.copytree(out,evidence/'receipt-apple')
