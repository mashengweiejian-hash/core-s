"""Native branch of the four platform pairs, exclusively in disposable trees."""
from base import *
from e2e import Trial
import check_native
import factory


class Recorded(Trial):
    def cargo(self,*args,rc=0):
        return run(self.key,["cargo",*args],self.work,self.env,ok=(rc,))[0]


def exercise(key,home,p,f,arm):
    parent=home/("通道 "+p["folder"])/"deep"
    t=Recorded(parent,"starter")
    t.key=key
    # Include a distinct random public indicator in the actual snapshot.
    indicator=factory.SAFE+"pub fn "+p["run"]+"(x:u8)->u8{x+0}\n"
    t.src.write_bytes((t.original+"\n"+indicator).encode())
    t.cargo("check","--workspace","--frozen")
    initial=t.core("check","--stats")
    assert initial["status"]=="PASS" and initial["coverage"]["roots"]==2
    snap=initial["snapshot"]
    store=parent/"target/core/v1"
    native=store/"native"
    folder=native/snap
    state,=store.glob("*/state.json")
    challenge=arm=="challenge"
    outcomes=[]
    if f=="ownership" and challenge:
        if ARM=="windows":
            alias=native/snap.upper()
            assert alias.name!=snap
            alias.mkdir()
            assert t.core("check",rc=2)["status"]=="UNKNOWN" and alias.is_dir()
            alias.rmdir()
            outcomes.append("refused case alias")
        folder.mkdir()
        other=folder/("core-rustc.exe" if ARM=="windows" else "env")
        if ARM=="windows":
            other.write_bytes(p["token"].encode())
        else:
            other.symlink_to("/bin/false")
        assert t.core("check",rc=2)["status"]=="UNKNOWN"
        if ARM=="windows":
            assert other.read_bytes()==p["token"].encode()
        else:
            assert os.readlink(other)=="/bin/false"
        other.unlink()
        folder.rmdir()
        outcomes.append("foreign object intact")
        away=state.parent.with_name("aside")
        outside=parent/"external"
        outside.mkdir()
        state.parent.rename(away)
        check_native.redirect(state.parent,outside)
        try:
            assert "result" not in t.core("query",t.symbol,rc=3)
            assert not list(outside.iterdir())
        finally:
            check_native.unlink_redirect(state.parent)
            away.rename(state.parent)
        outcomes.append("no writes across redirect")
    if f=="occupied" and challenge:
        if ARM=="windows":
            check_native.windows_busy(t,state)
            outcomes.append("sharing violation contained")
        else:
            # Hold an open reader over replacement. Old fd stays intact.
            import fcntl
            with state.open("rb") as old:
                fcntl.flock(old,fcntl.LOCK_EX)
                content=old.read()
                assert t.core("check")["status"]=="PASS"
                old.seek(0)
                assert old.read()==content and os.fstat(old.fileno()).st_ino!=state.stat().st_ino
            outcomes.append("atomic replacement while reader open")
    if f=="identity":
        attrs=t.src.stat()
        src=t.src.read_bytes()
        rewrite=src.replace(b"x+0",b"x+1") if challenge else src
        assert (src!=rewrite)==challenge
        t.src.write_bytes(rewrite)
        os.utime(t.src,ns=(attrs.st_atime_ns,attrs.st_mtime_ns))
        assert t.src.stat().st_mtime_ns==attrs.st_mtime_ns and len(src)==len(rewrite)
        if challenge:
            assert t.core("query",t.symbol,"--snapshot",snap,rc=2)["status"]=="STALE"
            j=t.core("check","--stats",rc=1)
            assert j["snapshot"]!=snap and any(d["code"]=="PANIC" and
                d["symbol"].endswith("::"+p["run"]) for d in j["diagnostics"])
            outcomes.append("stale and panic")
            t.src.write_bytes(src)
        else:
            assert t.core("query",t.symbol,"--snapshot",snap)["status"]=="PASS"
    if f=="interruption":
        if challenge:
            check_native.killed_writer(t,state,native)
            outcomes.append("pending killed / no reuse")
        else:
            assert t.core("check","--stats")["cache"]["reused"]
    last=t.core("check")
    assert last["status"]=="PASS" and last["snapshot"]==snap and not list(native.iterdir())
    switched=t.core("check","--rules","v0.3","--cold")
    assert switched["status"]=="PASS" and switched["snapshot"]!=snap
    return dict(controls=outcomes,recovered=True,snapshot=snap)
