"""Isolated registry readiness. No credential, remote registry, or upload."""
import difflib, json, os, shutil, subprocess, sys, tomllib, re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from package_check import ROOT,ORDER,sha,supply

def run(work):
    work=work.resolve()
    work.mkdir(mode=0o700)
    repo=work/'candidate'
    repo.mkdir()
    src=work/'sources'
    home=work/'empty'
    home.mkdir()
    index=work/'index'
    index.mkdir()
    reports=work/'reports'
    reports.mkdir()
    for f in ['Cargo.toml','Cargo.lock']: shutil.copy(ROOT/f,repo)
    shutil.copytree(ROOT/'crates',repo/'crates',ignore=shutil.ignore_patterns('target'))
    env={k:v for k,v in os.environ.items() if k.upper() in
         'PATH SYSTEMROOT WINDIR HOME USERPROFILE TEMP TMP TMPDIR COMSPEC PATHEXT LANG LC_ALL SDKROOT RUSTUP_HOME RUSTUP_TOOLCHAIN NUMBER_OF_PROCESSORS CARGO_BUILD_JOBS LIB LIBPATH INCLUDE VCTOOLSINSTALLDIR'.split()}
    env.update(CARGO_NET_OFFLINE='true',CARGO_HTTP_PROXY='http://127.0.0.1:1',CARGO_HOME=os.environ['CARGO_HOME'],
               GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull)
    def call(*args,cwd=repo,local=False):
        p=subprocess.run(args,cwd=cwd,capture_output=True,env=env | ({'CARGO_NET_OFFLINE':'false'} if local else {}))
        if p.returncode:
            raise RuntimeError((args[:3],p.stderr.decode(errors='replace')[-1000:].replace(str(work),'<lab>')))
        return p
    call('cargo','vendor','--offline','--locked',str(src))
    # Cargo requires registry-index refresh on dry-run. Only a file: git index
    # is configured; the index has no service and HTTP is pointed at a closed port.
    (index/'config.json').write_text('{"dl":"file:///unused","api":"http://127.0.0.1:1"}')
    call('git','init','-q',cwd=index)
    call('git','add','config.json',cwd=index)
    call('git','-c','user.name=rehearsal','-c','user.email=local@example.invalid','commit','-qm','empty',cwd=index)
    (home/'config.toml').write_text('[source.crates-io]\nreplace-with="review"\n[source.review]\ndirectory='+
        json.dumps(str(src))+'\n[registries.rehearsal]\nindex='+json.dumps(index.as_uri())+'\n')
    env.update(CARGO_HOME=str(home))
    diff=[]
    for name in ORDER:
        path=repo/'crates'/name/'Cargo.toml'
        raw=path.read_text()
        assert raw.count('publish = false')==1
        new=raw.replace('publish = false\n','')
        diff.extend(difflib.unified_diff(raw.splitlines(True),new.splitlines(True),name,name))
        path.write_text(new,newline='\n')
    (reports/'temporary.diff').write_text(''.join(diff))
    data={}
    sdk={}
    approved={
        "core-spec":"e19d8794dcb4090ee721ad6e0eb53930b34027ccca705e6c443e290d3ea10b3e",
        "core-contracts":"e9250178d466598ed407a3a97208acc9c8cf1557442603da60faccc02bbb1a80",
    }
    import hashlib, tarfile
    def reviewed(name,flags):
        manifest=repo/'crates'/name/'Cargo.toml'
        proposed=manifest.read_bytes()
        manifest.write_bytes((ROOT/'crates'/name/'Cargo.toml').read_bytes())
        try:
            call('cargo','package','--offline','--no-verify',*flags)
            stem=f'{name}-0.4.0'
            with tarfile.open(repo/'target/package'/(stem+'.crate')) as tar:
                original=tar.extractfile(stem+'/Cargo.toml').read()
            assert hashlib.sha256(original).hexdigest()==approved[name],name
            parsed=tomllib.loads(original.decode())
            assert parsed['package'].pop('publish') in ([],False)
            return parsed
        finally:
            manifest.write_bytes(proposed)
    for name in ORDER:
        flags=['--allow-dirty','--locked','-p',name]
        if name in approved: sdk[name]=reviewed(name,flags)
        files=call('cargo','package','--list','--offline',*flags).stdout.decode().splitlines()
        assert {'Cargo.toml','Cargo.lock','LICENSE-MIT','LICENSE-APACHE'}<=set(files)
        call('cargo','package','--offline',*flags)
        arc=repo/'target/package'/f'{name}-0.4.0.crate'
        dry=call('cargo','publish','--registry','rehearsal','--dry-run',*flags,local=True)
        assert b'aborting upload due to dry run' in dry.stderr
        supply(arc,src)
        folder=src/arc.stem
        m=tomllib.loads((folder/'Cargo.toml').read_text())
        if name in sdk: assert m==sdk[name], name
        package=m['package']
        assert package['version']=='0.4.0' and package['name']==name and package['license']=='MIT OR Apache-2.0'
        assert package['repository']=='https://github.com/mashengweiejian-hash/core-s' and package['description']
        for k,v in m['dependencies'].items():
            assert v['version'] and 'path' not in v
            if k in ORDER: assert k in data and v['version']=='=0.4.0'
        call('cargo','check','--frozen',cwd=folder)
        data[name]=dict(files=files,registry='local-file',dry_run=True,reviewed=approved.get(name),manifest=sha(folder/'Cargo.toml'),archive=sha(arc),dependencies=m['dependencies'],
                        lock=sha(folder/'Cargo.lock'),license=package['license'],local='READY',ownership='NOT_CHECKED',
                        upstream='BLOCKED' if set(m['dependencies'])&set(ORDER) else 'NOT_CHECKED')
    consumer=work/'consumer'
    (consumer/'src').mkdir(parents=True)
    lines=['[package]','name="local-consumer"','version="0.0.0"','edition="2021"','[dependencies]']
    (consumer/'Cargo.toml').write_text('\n'.join(lines+[f'{n}="=0.4.0"' for n in ORDER if n!='cargo-core']))
    (consumer/'src/lib.rs').write_text('#[core_contracts::contract(no_alloc)] pub fn identity(a:u32)->u32{a}')
    call('cargo','generate-lockfile','--offline',cwd=consumer)
    call('cargo','check','--frozen',cwd=consumer)
    for name in ORDER[:2]:
        data[name]['source']=sha(src/f'{name}-0.4.0/src/lib.rs')
        assert data[name]['source']==sha(ROOT/'crates'/name/'src/lib.rs')
    assert not (home/'credentials.toml').exists() and sha(repo/'Cargo.lock')==sha(ROOT/'Cargo.lock')
    (reports/'registry.json').write_text(json.dumps(data,indent=2,sort_keys=True))
    print('5 local packages verified. No crates.io name, rights or availability assertion.')
if __name__=='__main__':run(Path(sys.argv[1]))
