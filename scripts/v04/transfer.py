"""Public minimal feasibility check. No copies of application targets or mutable evidence."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def run(work, env, *args):
    start=time.perf_counter()
    result=subprocess.run(['cargo',*args], cwd=work, env=env, capture_output=True, timeout=180)
    if result.returncode:
        raise RuntimeError((args[0],result.returncode,result.stderr[-350:]))
    return result.stdout,round((time.perf_counter()-start)*1000,2)


def crate(base, name, sdk, source):
    (base/'src').mkdir(parents=True)
    (base/'Cargo.toml').write_text(f'''[package]
name="{name}"
version="0.4.0"
edition="2021"
[workspace]
[dependencies]
core-contracts={{path="{os.path.relpath(sdk,base).replace(os.sep,'/')}/core-contracts",version="=0.4.0"}}
''')
    (base/'src/lib.rs').write_text(source)
    run(base,os.environ,'generate-lockfile','--offline')


def seed(root,sdk,env):
    source=root/'seed-src'
    crate(source,'pool_probe',sdk,'')
    out=root/'seed-out'
    value,ms=run(source,env,'check','--frozen','--lib','--target-dir',str(out),'--message-format=json')
    units=artifacts(value)
    print('producer',ms,units,flush=True)
    assert set(units)=={'pool_probe','syn','unicode_ident','proc_macro2','quote','core_spec','core_contracts','build-script-build'}
    return out


def artifacts(raw):
    return {a['target']['name']:a['fresh'] for a in map(json.loads,raw.splitlines()) if a['reason']=='compiler-artifact'}


def manifest(out):
    records=[]
    for f in out.rglob('*'):
        path=f.relative_to(out)
        if not f.is_file() or len(path.parts)<3 or path.parts[1] not in ['.fingerprint','deps','build']:
            continue
        assert not f.is_symlink()
        if 'pool_probe' in str(path):
            continue
        records.append((f.stat().st_mtime_ns,path.as_posix(),sha(f),bool(f.stat().st_mode&0o111)))
    return sorted(records)


def transfer(src,dst,records,freeze=False):
    t=time.perf_counter()
    dst.mkdir(mode=0o700)
    for _,path,digest,exe in records:
        a,b=src/path,dst/path
        assert not a.is_symlink() and a.is_file() and sha(a)==digest
        b.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(a,b)
        assert not b.samefile(a) and sha(b)==digest
        b.chmod((0o500 if exe else 0o400) | (0 if freeze else 0o200))
    if freeze and os.name!='nt':
        for p in dst.rglob('*'):
            if p.is_dir():p.chmod(0o500)
        dst.chmod(0o500)
    return round((time.perf_counter()-t)*1000,2)


def probe(root,source,observer):
    root.mkdir(mode=0o700)
    sdk=root/'crates'
    for name in ('core-spec','core-contracts'):
        shutil.copytree(source/'crates'/name,sdk/name)
    env=dict(os.environ,RUSTC=str(observer),M1_COMPILER=shutil.which('rustc'),M1_LOG=str(root/'trace'))
    project=root/'example'
    crate(project,'meter',sdk,'#[core_contracts::contract(no_alloc)] pub fn demo() {}')
    out=seed(root,sdk,env)
    records=manifest(out)
    pool=root/'pool'
    print('seal',transfer(out,pool,records,True),len(records),flush=True)
    for i in range(3):
        target=root/('cold' if i==0 else f'replica-{i}')
        copy=0 if not i else transfer(pool,target,records)
        log=root/'trace'
        log.write_bytes(b'')
        data,ms=run(project,env,'check','--lib','--target-dir',str(target),'--message-format=json','--frozen')
        result={'round':i,'copy_ms':copy,'check_ms':ms,'fresh':artifacts(data),
                'rustc':[x.split()[1] for x in log.read_text().splitlines()]}
        print(result,flush=True)
        (root/f'{i}.json').write_text(json.dumps(result))
        assert not result['fresh']['meter'] and 'meter' in result['rustc']
    return result
