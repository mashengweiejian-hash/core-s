"""Local Core S installer. Pin SHA256SUMS independently; never execute download scripts."""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
import io

MAX=64*1024**2
PROGRAM='cargo-core'+('.exe' if os.name=='nt' else '')
FILES={PROGRAM,'LICENSE-APACHE','LICENSE-MIT','THIRD-PARTY.txt','BUILD.json'}
RECEIPT='.core-install.json'

def need(ok):
    if not ok: raise ValueError('invalid or unowned installation input')

def target():
    key=(platform.system(),platform.machine().lower())
    return {('Linux','x86_64'):'x86_64-unknown-linux-gnu',
            ('Windows','amd64'):'x86_64-pc-windows-msvc',
            ('Darwin','arm64'):'aarch64-apple-darwin'}[key]

def package(version,host):
    need(re.fullmatch(r'\d+\.\d+\.\d+',version))
    return f'cargo-core-v{version}-{host}'+('.zip' if 'windows' in host else '.tar.gz')

def sha(data):
    return hashlib.sha256(data).hexdigest()

def safe(path,directory=False):
    info=path.lstat()
    need(not getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT)
    need(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink==1)
    return info

def read(path,limit=MAX):
    need(safe(path).st_size<=limit)
    with path.open('rb') as f: data=f.read(limit+1)
    need(len(data)<=limit)
    return data

def unpack(data,zipped):
    out={}
    def take(name,length,opener):
        need(name in FILES and name not in out and 0<length<=MAX-sum(map(len,out.values())))
        with opener() as stream:
            out[name]=stream.read(length+1)
        need(len(out[name])==length)
    if zipped:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            need(len(z.infolist())==len(FILES))
            for item in z.infolist():
                need(item.orig_filename==item.filename and not item.flag_bits&1)
                need(stat.S_IFMT(item.external_attr>>16) in (0,stat.S_IFREG) and not item.external_attr&0x410)
                take(item.filename,item.file_size,lambda:z.open(item))
    else:
        # Bound decompression independently of member metadata, including extensions.
        import gzip
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw=stream.read(MAX+1)
        need(len(raw)<=MAX)
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as t:
            for item in t:
                need(item.type in (b'0',b'\x00') and not item.linkname and not item.sparse and not item.pax_headers)
                take(item.name,item.size,lambda:t.extractfile(item))
    need(out.keys()==FILES)
    return out

def verify(folder,pin,version):
    safe(folder,True)
    host=target()
    name=package(version,host)
    raw=read(folder/'SHA256SUMS',1024)
    need(sha(raw)==pin)
    lines=raw.decode('ascii').splitlines()
    # Two local lines. Public releases also pin the source and, since 0.7, the VSIX.
    if len(lines)==2:
        names=[name,PROGRAM]
        exe=PROGRAM
    else:
        hosts=['aarch64-apple-darwin','x86_64-pc-windows-msvc','x86_64-unknown-linux-gnu']
        names=[package(version,h) for h in hosts]+[f'core-s-{version}.tar.gz']
        if tuple(map(int,version.split('.'))) >= (0,7,0):
            names.append(f'core-s-{version}.vsix')
        names+=[h+'/cargo-core'+('.exe' if 'windows' in h else '') for h in hosts]
        exe=host+'/'+PROGRAM
    need(len(lines)==len(names))
    sums={}
    for line,expected in zip(lines,names):
        digest,sep,key=line.partition('  ')
        need(sep and key==expected and re.fullmatch('[0-9a-f]{64}',digest))
        sums[key]=digest
    blob=read(folder/name)
    need(sha(blob)==sums[name])
    parts=unpack(blob,name.endswith('.zip'))
    need(sha(parts[PROGRAM])==sums[exe])
    meta=json.loads(parts['BUILD.json'])
    need(meta['target']==host and meta['version']==version and meta['binary']==sha(parts[PROGRAM]))
    need(meta['commands']==['check','query','impact','verify','replay'])
    return blob,parts

def current(path):
    safe(path,True)
    if os.name!='nt':
        need(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o022)
    need({p.name for p in path.iterdir()}==FILES|{RECEIPT})
    meta=json.loads(read(path/RECEIPT,2048))
    need(meta=={'schema':1,'files':{n:sha(read(path/n)) for n in FILES}})
    return meta

def check_parent(dest):
    need(dest.is_absolute() and '..' not in dest.parts and dest.name and dest.parent.is_dir())
    for p in dest.parents: safe(p,True)
    if os.name!='nt':
        s=dest.parent.stat()
        need(s.st_uid==os.getuid() and not s.st_mode&0o022)

def unlocked(dest):
    """On Windows deny the upgrade if a file/directory cannot be deleted."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes as w
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    open_handle = api.CreateFileW
    open_handle.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    open_handle.restype = w.HANDLE
    def probe(path, access):
        # OPEN_EXISTING: request rights only. Never truncate or write the file.
        h = open_handle(str(path), access, 7, None, 3, 0x02000000, None)
        if h == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        if not api.CloseHandle(w.HANDLE(h)):
            raise ctypes.WinError(ctypes.get_last_error())

    delete = 0x10000
    for path in [dest, *dest.iterdir()]:
        probe(path, delete)
    # An image section can outlive the file handle. DELETE alone can then
    # succeed even while the installed executable is running.
    probe(dest/PROGRAM, delete | 0x0002)  # DELETE | FILE_WRITE_DATA


def swap(dest, stage, backup, expected):
    # Operate only inside a private prefix. Publish the executable last.
    if expected is None:
        need(not os.path.lexists(dest))
        stage.rename(dest)
        return
    need(current(dest) == expected)
    unlocked(dest)
    if stage is None:
        dest.rename(backup)
        return
    shutil.copytree(dest, backup, symlinks=True)
    need(current(backup) == expected and current(dest) == expected)
    published = []
    try:
        for name in [*sorted(FILES - {PROGRAM}), RECEIPT, PROGRAM]:
            os.replace(stage/name, dest/name)
            published.append(name)
        current(dest)
    except BaseException:
        for name in reversed(published):
            os.replace(backup/name, dest/name)
        need(current(dest) == expected)
        shutil.rmtree(backup)
        raise


def apply(dest,folder=None,pin=None,version=None,upgrade=False):
    check_parent(dest)
    lock=dest.parent/('.'+dest.name+'.lock')
    lock.mkdir(mode=0o700)
    backup=lock/'original'
    stage=lock/'staged'
    try:
        exists=os.path.lexists(dest)
        old=current(dest) if exists else None
        if folder is None:
            need(old is not None)
            swap(dest,None,backup,old)
        else:
            _,parts=verify(folder,pin,version)
            meta={'schema':1,'files':{n:sha(b) for n,b in parts.items()}}
            if old==meta:return
            need(old is None or upgrade)
            stage.mkdir(mode=0o700)
            for n,b in parts.items():
                (stage/n).write_bytes(b)
            (stage/PROGRAM).chmod(0o700)
            (stage/RECEIPT).write_text(json.dumps(meta))
            current(stage)
            out=subprocess.run([stage/PROGRAM,'--version'],cwd=stage,stdin=subprocess.DEVNULL,
                               env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH')},
                               timeout=15,check=True,capture_output=True)
            need(out.stdout.decode().split()[:2]==['cargo-core',version])
            current(stage)
            swap(dest,stage,backup,old)
        if backup.exists():
            current(backup)
            shutil.rmtree(backup)
    finally:
        if stage.exists():shutil.rmtree(stage)
        # A failed filesystem rollback leaves the verified original in the
        # locked recovery directory. Do not delete it or overwrite on retry.
        if not backup.exists():lock.rmdir()

def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['install','uninstall'])
    p.add_argument('--dest',type=Path,required=True)
    p.add_argument('--from-dir',type=Path)
    p.add_argument('--manifest-sha256')
    p.add_argument('--version')
    p.add_argument('--upgrade',action='store_true')
    a=p.parse_args()
    need((a.action=='install')==(a.from_dir is not None))
    if a.action=='install':need(a.version and a.manifest_sha256)
    apply(a.dest,a.from_dir,a.manifest_sha256,a.version,a.upgrade)

if __name__=='__main__':main()
