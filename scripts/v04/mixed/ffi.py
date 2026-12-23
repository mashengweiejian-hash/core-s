"""Link a real one-symbol archive into the external crate. No dynamic lookup."""
import json
import os
from pathlib import Path
import shutil
from lab import QUOTE, T, V, sha


def ffi(x,pair,stale):
    base={f'invoice_import::ledger::{n}':V for n in ('debit','reverse','covers')}
    source=x.work/'native.rs'
    obj=x.work/'native.o'
    source.write_text('#![no_std]\n#[no_mangle] pub extern "C" fn tariff(x:u32)->u32 {x/100}\n', newline='\n')
    x.run('rustc','--crate-type','lib','--emit=obj',source,'-o',obj)
    archive=x.provider/('tariff.lib' if os.name=='nt' else 'tariff.a')
    ar=shutil.which('llvm-ar') or (shutil.which('ar') if os.name!='nt' else None)
    if not ar and os.name=='nt':
        exe=Path('C:/Program Files/LLVM/bin/llvm-ar.exe')
        if exe.is_file():
            ar=str(exe)
    assert ar
    x.run(ar,'crs',archive,obj)
    # The compiler needs a native search entry to bundle even an absolute verbatim name.
    x.env['RUSTFLAGS']='-Lnative=.'
    x.env['CARGO_TARGET_DIR']=str(x.work/'ffi-target')
    raw=archive.read_bytes()
    name=json.dumps(str(archive),ensure_ascii=False)
    provider=x.provider/'src/lib.rs'
    provider.write_text(f'''#[link(name={name}, kind="static", modifiers="+verbatim")]
unsafe extern "C" {{ fn tariff(x:u32)->u32; }}
pub fn basis(x:u32)->u32 {{ unsafe {{ tariff(x) }} }}
''', newline='\n')
    declaration=x.original.replace('kind = "rust"','kind = "ffi"')+f'''
abi = "C"
link_name = "tariff"
library = {name}
library_sha256 = "{sha(raw)}"
no_callback = true
no_unwind = true
memory = "scalar-only"
resolution = "static-verbatim"
'''
    x.manifest.write_text(declaration, newline='\n')
    permits=x.grants()
    x.install(permits)
    x.run('cargo','test','--frozen')
    x.record('static-archive-execution',library=sha(raw))
    doc=pair(x,'ffi-granted',base|{QUOTE:T})
    snapshot=doc['snapshot']
    x.install({})
    stale(x,'ffi-revoked',snapshot)
    pair(x,'ffi-revoked',base|{QUOTE:'unknown'},expected='BOUNDARY_UNAPPROVED')
    # An added archive member changes identity, while the original symbol still links.
    more=x.work/'extra.o'
    source.write_text(source.read_text().replace('tariff','additional'), newline='\n')
    x.run('rustc','--crate-type','lib','--emit=obj',source,'-o',more)
    x.run(ar,'r',archive,more)
    assert sha(archive.read_bytes())!=sha(raw)
    x.install(permits)
    stale(x,'ffi-changed',snapshot)
    pair(x,'ffi-new-bytes',base|{QUOTE:'unknown'},expected='BOUNDARY_UNAPPROVED')
    x.install(x.grants())
    pair(x,'ffi-wrong-digest',base|{QUOTE:'unknown'},expected='FFI_LIBRARY')
    archive.write_bytes(raw)
    for label,old,new,why in [
        ('dynamic','static-verbatim','dynamic','FFI_LIBRARY'),
        ('callback','no_callback = true','no_callback = false','FFI_LIBRARY'),
        ('unwind','no_unwind = true','no_unwind = false','FFI_LIBRARY'),
        ('abi','abi = "C"','abi = "system"','FFI_LIBRARY'),
        ('symbol','link_name = "tariff"','link_name = "wrong"','BOUNDARY_SIGNATURE')]:
        x.manifest.write_text(declaration.replace(old,new), newline='\n')
        x.install(x.grants())
        pair(x,'ffi-'+label,base|{QUOTE:'unknown'},expected=why)
    x.manifest.write_text(declaration, newline='\n')
    x.install(permits)
    pair(x,'ffi-restored',base|{QUOTE:T})
