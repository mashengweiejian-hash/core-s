"""Build a private rehearsal bundle and exercise both local installation paths."""
from install import *
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import threading,sys,time,tomllib,subprocess,contextlib
from unittest.mock import patch
from pathlib import Path
import install

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
V='0.3.0'
REPO='https://github.com/mashengweiejian-hash/core-s'
TEMPLATE='''
[package.metadata.binstall]
pkg-url = "{ repo }/releases/download/v{ version }/{ name }-v{ version }-{ target }.tar.gz"
pkg-fmt = "tgz"
bin-dir = "{ bin }{ binary-ext }"

[package.metadata.binstall.overrides.x86_64-pc-windows-msvc]
pkg-url = "{ repo }/releases/download/v{ version }/{ name }-v{ version }-{ target }.zip"
pkg-fmt = "zip"
'''

def encode(v):
    return (json.dumps(v,sort_keys=True,indent=2)+'\n').encode()

def output(*args):
    return subprocess.check_output(args,text=True,stderr=subprocess.STDOUT).strip()

def platform_data(binary):
    if sys.platform=='darwin':
        arch=output('lipo','-archs',binary)
        need(arch=='arm64')
        info=output('otool','-l',binary)
        return dict(architecture=arch,minimum=re.search(r'minos\s+(\S+)',info)[1],
                    dylibs=[s.split()[0] for s in output('otool','-L',binary).splitlines()[1:]],
                    signature=output('codesign','-dv',binary).split('Signature=')[-1].splitlines()[0])
    if os.name=='nt':
        headers=output('dumpbin','/headers',binary)
        libs=[s.strip() for s in output('dumpbin','/dependents',binary).splitlines() if s.lower().endswith('.dll')]
        need('machine (x64)' in headers and libs)
        return dict(dll=libs,crt='dynamic' if any('VCRUNTIME' in s.upper() for s in libs) else 'static',
                    minimum=re.search(r'(\d+\.\d+) subsystem version',headers,re.I)[1])
    versions=re.findall(r'GLIBC_([\d.]+)',output('readelf','-V',binary))
    return dict(glibc=max(versions,key=lambda s:tuple(map(int,s.split('.')))),
                needed=re.findall(r'Shared library: \[(.*?)\]',output('readelf','-d',binary)))

def notices():
    rows=['Locked dependencies (includes optional and platform-specific packages)']
    for p in tomllib.loads((ROOT/'Cargo.lock').read_text())['package']:
        if 'source' not in p: continue
        name=p['name']+'-'+p['version']
        arc=next(a for a in (Path(os.environ['CARGO_HOME'])/'registry/cache').glob('*/'+name+'.crate')
                 if sha(a.read_bytes())==p['checksum'])
        with tarfile.open(arc) as tar:
            license_id=tomllib.loads(tar.extractfile(name+'/Cargo.toml').read().decode())['package']['license']
            rows+=['',name,license_id,p['source'],p['checksum']]
            for entry in tar:
                if entry.isfile() and re.fullmatch('[^/]+/(LICENSE|COPYRIGHT|NOTICE)[^/]*',entry.name,re.I):
                    rows.append(tar.extractfile(entry).read().decode(errors='replace'))
    return '\n'.join(rows).encode()

def archive(files,windows=False):
    buf=io.BytesIO()
    if windows:
        with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
            for name,blob in files.items():
                item=zipfile.ZipInfo(name)
                item.create_system=3
                item.external_attr=(stat.S_IFREG|(0o755 if name==PROGRAM else 0o644))<<16
                z.writestr(item,blob,compress_type=zipfile.ZIP_DEFLATED)
    else:
        with tarfile.open(fileobj=buf,mode='w:gz',format=tarfile.USTAR_FORMAT) as t:
            for name,blob in files.items():
                m=tarfile.TarInfo(name)
                m.mode=0o755 if name==PROGRAM else 0o644
                m.size=len(blob)
                t.addfile(m,io.BytesIO(blob))
    return buf.getvalue()

def bundle(folder,binary,revision):
    folder.mkdir()
    host=target()
    name=package(V,host)
    compiler=output('rustc','-vV')
    need('host: '+host in compiler and re.fullmatch('[a-f0-9]{40}',revision))
    raw=read(binary)
    meta=dict(target=host,version=V,revision=revision,binary=sha(raw),lock=sha((ROOT/'Cargo.lock').read_bytes()),
              cargo=output('cargo','--version'),rustc=compiler,platform=platform_data(binary),
              commands=['check','query','impact','verify','replay'],build='cargo install --path crates/cargo-core --offline --locked',
              channel='local-rehearsal-only',signature='no release signature',sdk='0.3.0')
    files={n:(ROOT/n).read_bytes() for n in ('LICENSE-APACHE','LICENSE-MIT')}
    files.update({PROGRAM:raw,'THIRD-PARTY.txt':notices(),'BUILD.json':encode(meta)})
    blob=archive(files,os.name=='nt')
    (folder/name).write_bytes(blob)
    sums=(sha(blob)+'  '+name+'\n'+sha(raw)+'  '+PROGRAM+'\n').encode()
    (folder/'SHA256SUMS').write_bytes(sums)
    return sha(sums),meta

def exercise(prefix,env):
    env=env|{'PATH':str(prefix)+os.pathsep+env['PATH']}
    need((prefix/PROGRAM).samefile(shutil.which('cargo-core',path=env['PATH'])))
    # A per-workspace temporary project exercises five actual commands, including
    # verify on a mutation and replay of the saved identifier before/after repair.
    subprocess.run([sys.executable,'-B',ROOT/'scripts/e2e.py','starter','--rules','v0.4'],
                   check=True,cwd=ROOT,env=env,stdout=subprocess.DEVNULL,timeout=300)

def mirror(work,client,folder,pin):
    blob,files=verify(folder,pin,V)
    name=package(V,target())
    uri='/releases/download/v'+V+'/'+name
    pkg=work/'manifest'
    (pkg/'src').mkdir(parents=True)
    (pkg/'src/main.rs').write_text('compile_error!("source builds forbidden");')
    raw=(ROOT/'crates/cargo-core/Cargo.toml').read_text().split('[dependencies]')[0]+TEMPLATE
    m=tomllib.loads(raw)['package']
    b=m['metadata']['binstall']
    spec=b['overrides'].get(target(),b)
    url=spec['pkg-url']
    for k,v in [('name',m['name']),('repo',m['repository']),('version',m['version']),('target',target())]:
        url=url.replace('{ '+k+' }',v)
    need(url==REPO+uri and b['bin-dir']=='{ bin }{ binary-ext }')
    records=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_HEAD(self):
            records.append([self.command,self.path])
            if self.path!=uri:
                self.send_error(404)
                return False
            self.send_response(200)
            self.send_header('Content-Length',str(len(blob)))
            self.end_headers()
            return True
        def do_GET(self):
            if self.do_HEAD():self.wfile.write(blob)
    dest=work/'binstall'
    dest.mkdir()
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','SYSTEMDRIVE','WINDIR','TEMP','TMP','TMPDIR','PATH','LANG','RUSTUP_HOME','RUSTUP_TOOLCHAIN')}
    env.update(PATH=str(dest),CARGO_HOME=str(work/'b-home'),CARGO_NET_OFFLINE='true',HOME=str(work),USERPROFILE=str(work),
               NO_PROXY='127.0.0.1,localhost',HTTPS_PROXY='http://127.0.0.1:1',HTTP_PROXY='http://127.0.0.1:1')
    need(output(client,'-V').endswith('1.30.0'))
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            path=pkg/'Cargo.toml'
            path.write_text(raw.replace(REPO,'http://127.0.0.1:'+str(server.server_port)))
            proc=subprocess.run([client,'--manifest-path',path,'--strategies','crate-meta-data','--no-confirm',
                       '--no-discover-github-token','--disable-telemetry','--no-track','--install-path',dest,
                       '--targets',target(),'--allow-insecure-http','cargo-core'],cwd=pkg,env=env,capture_output=True,timeout=80)
            if proc.returncode:raise RuntimeError((proc.returncode,proc.stderr.decode(errors='replace')[-850:]))
        finally:server.shutdown();t.join()
    print('client traffic',records,flush=True)
    need(['GET',uri] in records and all(path in (uri,'/') for _,path in records))
    need(read(dest/PROGRAM)==files[PROGRAM] and output(dest/PROGRAM,'--version').split()[1]==V)
    return dest,url,records

def run(folder,binary,client,revision):
    folder.mkdir(mode=0o700)
    out=folder/'bundle'
    pin,meta=bundle(out,binary,revision)
    name=package(V,target())
    print('private bundle',name,pin,flush=True)
    home=folder/'empty-home'
    home.mkdir(mode=0o700)
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','LANG')}
    env.update(PATH=str(home),HOME=str(home),USERPROFILE=str(home),CARGO_HOME=str(home))
    dest=folder/'ordinary'
    cmd=[sys.executable,'-I',HERE/'install.py','install','--from-dir',out,'--manifest-sha256',pin,'--version',V,'--dest',dest]
    start=time.monotonic()
    subprocess.run(cmd,check=True,env=env,cwd=home)
    elapsed=time.monotonic()-start
    need(sha(read(dest/PROGRAM))==meta['binary'])
    subprocess.run([dest/PROGRAM,'--version'],check=True,env=env,cwd=home)
    need(not list(home.iterdir()))
    other,url,req=mirror(folder,client,out,pin)
    proof=dict(build=meta,pin=pin,url=url,requests=req,bytes=(out/name).stat().st_size,install_s=elapsed,client='1.30.0',
               registration=dict(source_files=1,manifest=1),global_config_writes=0,compiler_installs=0)
    print('verified two copies',meta['binary'],flush=True)
    for d in (dest,other):
        exercise(d,dict(os.environ))
        print(d.name,'five commands, bound replay OK',flush=True)
    (folder/'receipt.json').write_bytes(encode(proof))

if __name__=='__main__':run(*(Path(p).resolve() for p in sys.argv[1:4]),sys.argv[4])
