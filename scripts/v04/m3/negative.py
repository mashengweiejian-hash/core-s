"""Host-native installation exceptions. All paths are private fixtures."""
import warnings
from dist import *
from install import *

def refuse(f):
    try:f()
    except (ValueError,FileExistsError,PermissionError,OSError,tarfile.TarError,zipfile.BadZipFile):
        return
    raise AssertionError('operation should fail')

def malformed():
    tiny={k:b'bytes' for k in FILES}
    cases=[]
    for win in (False,True):
        for entry in ['../x','/abs','C:/file','a\\b',PROGRAM.upper(),'bad','skip','link','duplicate','large','./','../','x:y','x//y']:
            feed=dict(tiny)
            feed.pop('LICENSE-MIT')
            if entry!='skip':feed[entry]=b'a'
            stream=io.BytesIO()
            if win:
                with zipfile.ZipFile(stream,'w') as z, warnings.catch_warnings():
                    warnings.simplefilter('ignore',UserWarning)
                    for name,v in feed.items():
                        item=zipfile.ZipInfo({'duplicate':PROGRAM,'link':'LICENSE-MIT','large':'LICENSE-MIT'}.get(name,name))
                        if name=='link':item.external_attr=(stat.S_IFLNK|0o777)<<16
                        z.writestr(item,v)
            else:
                with tarfile.open(fileobj=stream,mode='w:gz') as t:
                    for name,v in feed.items():
                        item=tarfile.TarInfo({'duplicate':PROGRAM,'link':'LICENSE-MIT','large':'LICENSE-MIT'}.get(name,name))
                        if name=='link':item.type=tarfile.SYMTYPE;item.linkname='../x'
                        else:item.size=len(v)
                        t.addfile(item,io.BytesIO(v))
            if entry=='large':
                with patch.object(install,'MAX',len(FILES)*3):
                    refuse(lambda:unpack(stream.getvalue(),win))
            else:refuse(lambda:unpack(stream.getvalue(),win))
            cases.append(('zip' if win else 'tar')+':'+entry)
    return cases

def run(d):
    broken=malformed()
    cert=json.loads(read(d/'receipt.json'))
    bundle=d/'bundle'
    pin=cert['pin']
    blob,files=verify(bundle,pin,V)
    path=d/'研发 private'
    path.parent.chmod(0o700)
    action=lambda:apply(path,bundle,pin,V,True)
    other=d/'external'
    other.write_bytes(b'preserve')
    action()
    original=current(path)
    action()
    assert current(path)==original
    # A different owned receipt is installed in an isolated directory. The
    # reviewed binary is identical, the package notices differ.
    upgrade=d/'upgrade'
    upgrade.mkdir()
    files['THIRD-PARTY.txt']+=b'\nlocal upgrade control\n'
    name=package(V,target())
    raw=archive(files,os.name=='nt')
    (upgrade/name).write_bytes(raw)
    sums=(sha(raw)+'  '+name+'\n'+sha(files[PROGRAM])+'  '+PROGRAM+'\n').encode()
    (upgrade/'SHA256SUMS').write_bytes(sums)
    update=lambda:apply(path,upgrade,sha(sums),V,True)
    refuse(lambda:apply(path,upgrade,sha(sums),V))
    refuse(lambda:apply(path,bundle,'f'*64,V))
    with patch.object(install.subprocess,'run',side_effect=AssertionError('unchecked program')):
        wrong=dict(files)
        wrong['BUILD.json']=encode(json.loads(files['BUILD.json'])|dict(target='other'))
        data=archive(wrong,os.name=='nt')
        poison=sums.replace(sha(raw).encode(),sha(data).encode())
        (upgrade/'SHA256SUMS').write_bytes(poison)
        (upgrade/name).write_bytes(data)
        refuse(lambda:apply(path,upgrade,sha(poison),V,True))
        (upgrade/'SHA256SUMS').write_bytes(sums)
        (upgrade/name).write_bytes(raw[:512])
        refuse(update)
        assert current(path)==original
    (upgrade/name).write_bytes(raw)
    lock=d/('.'+path.name+'.lock')
    lock.mkdir()
    refuse(update)
    lock.rmdir()
    replace=os.replace
    def fault(p,dst):
        if p.parent.name=='staged' and p.name==PROGRAM:raise OSError('interrupt')
        return replace(p,dst)
    with patch.object(os,'replace',fault):refuse(update)
    assert current(path)==original
    if os.name=='nt':
        # Deny delete access to the old installation directory while upgrading.
        import ctypes
        from ctypes import wintypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        create=api.CreateFileW
        create.restype=wintypes.HANDLE
        create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        for owned in (path, path/PROGRAM):
            h=create(str(owned),0x80,3,None,3,0x02000000,None)
            need(h!=ctypes.c_void_p(-1).value)
            try:
                refuse(update)
                refuse(lambda:apply(path))
            finally:api.CloseHandle(wintypes.HANDLE(h))
            assert current(path)==original
    update()
    assert current(path)!=original
    path2=d/'space only'
    apply(path2,bundle,pin,V)
    apply(path2)
    assert not path2.exists()
    foreign=path/'local'
    foreign.write_bytes(b'foreign')
    refuse(action)
    refuse(lambda:apply(path))
    assert foreign.read_bytes()==b'foreign'
    foreign.unlink()
    apply(path)
    need(not path.exists() and other.read_bytes()==b'preserve' and verify(bundle,pin,V)[0]==blob)
    (d/'negative.json').write_bytes(encode(dict(malformed=broken,rejected=len(broken),upgrade=True,rollback=True,
        locked=os.name=='nt',ordinary=True,spaces=True,unicode=True,foreign=True,uninstalled=True)))
    print('installer negative matrix OK',len(broken))
if __name__=='__main__':run(Path(sys.argv[1]).resolve())
