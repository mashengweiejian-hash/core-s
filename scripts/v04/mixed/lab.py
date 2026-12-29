"""Isolated M2 developer fixtures. Never install a policy into a real account."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FROZEN = json.loads((HERE / 'frozen.json').read_bytes())
REG = 'registry+https://github.com/rust-lang/crates.io-index'
FLAGS = ['--rules','v0.8','--schema','core.agent.v3']
QUOTE = 'invoice_import::pricing::quote'
DEBIT = 'invoice_import::ledger::debit'
T = "trusted_boundary"
V = "verified"


def encode(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree(folder):
    files = {p.relative_to(folder).as_posix(): sha(p.read_bytes()) for p in folder.rglob('*')
             if p.is_file() and p.name not in ('.cargo-checksum.json', '.cargo-ok')}
    return sha(''.join(f'{k}:{files[k]}\n' for k in sorted(files)).encode())


def snapshot(work, app):
    """Root Cargo.lock already fetches the exact set, including derive's own syn."""
    lock = app / 'Cargo.lock'
    assert sha(lock.read_bytes()) == FROZEN['lock']
    src = work / 'sources'
    src.mkdir()
    cache = Path(os.environ.get('CARGO_HOME', Path.home()/'.cargo'))/'registry/cache'
    approved = {}
    for p in tomllib.loads(lock.read_text())['package']:
        if 'checksum' not in p:
            continue
        name = p['name']+'-'+p['version']
        arc = next(a for a in cache.glob('*/'+name+'.crate') if sha(a.read_bytes()) == p['checksum'])
        assert p['source'] == REG
        with tarfile.open(arc) as t:
            assert all(m.name.startswith(name+'/') and (m.isfile() or m.isdir()) for m in t)
            t.extractall(src, filter='data')
        d = src/name
        raw = {x.relative_to(d).as_posix():sha(x.read_bytes()) for x in d.rglob('*') if x.is_file()}
        assert tree(d) == FROZEN['trees'][name]
        (d/'.cargo-checksum.json').write_bytes(encode(dict(files=raw, package=p['checksum'])))
        approved[name] = dict(source=REG, sha256=tree(d), expires=1893456000)
    assert approved.keys() == FROZEN['trees'].keys()
    return approved


def set_owner(path):
    sid = subprocess.check_output(['whoami','/user','/fo','csv','/nh'],text=True).strip().split(',')[-1].strip('"')
    assert sid.startswith('S-')
    subprocess.run(['icacls', str(path), '/setowner', '*'+sid], check=True, stdout=subprocess.DEVNULL)
    return sid


def protect(folder):
    if os.name != 'nt':
        folder.mkdir(mode=0o700)
    else:
        # Supply the protected DACL and owner in the directory creation call.
        # No preexisting descriptor or inherited grant may survive.
        assert not folder.exists()
        check = """
        $ErrorActionPreference = 'Stop'
        $path = $env:LAB_POLICY_DIR
        $s = [System.Security.Principal.SecurityIdentifier]
        $id = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $descriptor = New-Object System.Security.AccessControl.DirectorySecurity
        $descriptor.SetSecurityDescriptorSddlForm("O:${id}D:P(A;OICI;FA;;;${id})")
        [void][System.IO.Directory]::CreateDirectory($path, $descriptor)
        $a = [System.IO.Directory]::GetAccessControl($path)
        $aces = $a.GetAccessRules($true,$true,$s)
        if ($a.GetOwner($s).Value -ne $id) {throw 'Lab directory owner mismatch'}
        if (-not $a.AreAccessRulesProtected) {throw 'Inherited lab ACL'}
        if ($aces.Count -ne 1) {throw 'Unexpected lab ACE count'}
        if ($aces[0].IdentityReference.Value -ne $id) {throw 'Lab ACE owner mismatch'}
        """
        subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',check],
                       env=os.environ | {'LAB_POLICY_DIR':str(folder)},check=True)


class Lab:
    def __init__(self, work, cli):
        assert __debug__ and os.environ.get('CARGO_NET_OFFLINE') == 'true'
        self.work = work.resolve()
        self.work.mkdir(mode=0o700)
        self.out = self.work/'records'
        self.out.mkdir()
        self.app = self.work/'repo/examples/invoice-import'
        self.provider = self.work/'repo/scripts/v04/mixed/provider'
        self.cli = cli.resolve()
        assert self.cli.is_file()
        for src,dst in [(ROOT/'examples/invoice-import', self.app), (HERE/'provider',self.provider)]:
            shutil.copytree(src,dst,ignore=shutil.ignore_patterns('target'))
        assert tree(self.provider)==FROZEN['provider']
        for path in ['Cargo.toml','crates/core-spec','crates/core-contracts']:
            src=ROOT/path
            dst=self.work/'repo'/path
            if src.is_file():
                shutil.copyfile(src,dst)
            else:
                shutil.copytree(src,dst,ignore=shutil.ignore_patterns('target'))
        self.build=snapshot(self.work,self.app)
        self.home=self.work/'owner'
        self.home.mkdir(mode=0o700)
        cargo=self.work/'empty'
        cargo.mkdir()
        # Keep this source-only for v0.8. CARGO_NET_OFFLINE below applies to all children.
        (cargo/'config.toml').write_text('[source.crates-io]\nreplace-with = "sealed"\n[source.sealed]\ndirectory = '+
                                         json.dumps((self.work/'sources').as_posix())+'\n', newline='\n')
        self.env={k:v for k,v in os.environ.items() if k.upper() in {
            'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','COMSPEC','PATHEXT','LANG','LC_ALL','SDKROOT',
            'PROCESSOR_ARCHITECTURE','LOCALAPPDATA','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMW6432','RUSTUP_TOOLCHAIN',
            'NUMBER_OF_PROCESSORS','CARGO_BUILD_JOBS','LIB','LIBPATH','INCLUDE','VCTOOLSINSTALLDIR'}}
        self.env.update(HOME=str(self.home),USERPROFILE=str(self.home),CARGO_HOME=str(cargo),
                        RUSTUP_HOME=os.environ.get('RUSTUP_HOME',str(Path.home()/'.rustup')),
                        PATH=str(self.cli.parent)+os.pathsep+os.environ['PATH'],
                        CARGO_NET_OFFLINE='true',CARGO_INCREMENTAL='0')
        self.env['CARGO_PROFILE_DEV_DEBUG']='0'
        # Only activate build combinations frozen with the reviewed lockfile.
        review=json.loads((HERE/'features.json').read_bytes())
        for key,entry in self.build.items():
            entry['features']=review[key]
        self.policy=self.home/'.core-s-policy-v1/approvals.json'
        self.host=self.run('rustc','-vV').stdout.decode().split('host: ')[1].splitlines()[0]
        self.manifest=self.app/'Cargo.toml'
        self.manifest.write_text(self.manifest.read_text().replace('aarch64-apple-darwin',self.host), newline='\n')
        self.original=self.manifest.read_text()
        self.rows=[]
        self.record('registered',spec=sha((HERE/'frozen.json').read_bytes()),sources=FROZEN,
                    features=sha((HERE/'features.json').read_bytes()),host=self.host,cli=sha(self.cli.read_bytes()),manifest=sha(self.manifest.read_bytes()))

    def record(self,case,**facts):
        with (self.out/'events.jsonl').open('ab') as f:
            f.write(encode(dict(case=case,**facts))+b'\n')
        print(case,flush=True)

    def run(self,*args,check=True,env=None):
        p=subprocess.run(args,cwd=self.app,env=env or self.env,capture_output=True,timeout=240)
        if check and p.returncode:
            raise RuntimeError((args[0],p.returncode,p.stderr.decode(errors='replace')[-1100:].replace(str(self.work),'<lab>')))
        return p

    def grants(self):
        m=json.loads(self.run('cargo','metadata','--frozen','--format-version=1').stdout)
        dep=next(p for p in m['packages'] if p['name']=='exchange-quote')
        features=next(n['features'] for n in m['resolve']['nodes'] if n['id']==dep['id'])
        actual=[m['workspace_members'][0],dep['id'],dep['version'],tree(self.provider),features]
        config=dict(package=None,target=None,features=[],profile='dev',rules=FLAGS[1],schema='core.agent.v3')
        return {row['id']:dict(digest=sha(encode([row,actual,config])),roots=row['roots'],expires=row['expires'])
                for row in m['metadata']['core']['trusted_boundary']}

    def install(self, grants, build=None):
        assert self.policy.parent.parent==self.work/'owner'
        if self.policy.exists():
            self.policy.chmod(0o600)
            self.policy.unlink()
        else:
            protect(self.policy.parent)
        self.policy.write_bytes(encode(dict(version=1,build=self.build if build is None else build,boundaries=grants)))
        if os.name=='nt':
            set_owner(self.policy)
        self.policy.chmod(0o400)

    def call(self,*args,flags=FLAGS,cargo=False):
        cmd=['cargo','core'] if cargo else [self.cli]
        p=self.run(*cmd,*args,'--json',*flags,check=False)
        body=json.loads(p.stdout)
        if flags==FLAGS:
            assert body['schema']=='core.agent.v3' and body['strict_exit_code']==body['effective_exit_code']==p.returncode
        return p.returncode,body
