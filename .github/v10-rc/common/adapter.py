"""One child under rc_guard. Only watchdog control frames on stdout."""
import os
import signal
import subprocess as sp
import sys
import time
import threading
from pathlib import Path
from freeze import save, sha, ROOT
import official_assets as assets
sys.path.insert(0,str(ROOT/"scripts/rc_guard"))
import control

out=Path(sys.argv[1])
phase=sys.argv[2]
guard=Path(os.environ["STOP_ROOT"])
log=out/"logs"/(phase+".log")
halt=threading.Event()


def interrupt(why):
    control.stop(guard,phase,why)
    halt.set()


def reader():
    if os.read(0,20)==b"STOP\n":
        interrupt("watchdog")
    else:
        interrupt("disconnect")


def drain(child):
    # The parent owns the group / Windows Job. Also drain nested Unix sessions.
    if os.name=="nt":
        if child.poll() is None:
            child.terminate()
        return
    def table():
        ps=sp.check_output(["ps","-axo","pid=,ppid=,uid=,lstart="],text=True,timeout=1)
        return {int(pid):(int(pp),born) for pid,pp,uid,born in
                (line.split(None,3) for line in ps.splitlines()) if int(uid)==os.getuid()}
    snapshot=table()
    ours={child.pid}
    while True:
        ids=ours|{p for p,(pp,_) in snapshot.items() if pp in ours}
        if ids==ours: break
        ours=ids
    for s in (signal.SIGTERM,signal.SIGKILL):
        cur=table()
        for pid in ours:
            if pid in cur and pid in snapshot and cur[pid][1]==snapshot[pid][1]:
                try: os.kill(pid,s)
                except ProcessLookupError: pass
        time.sleep(.25)


def main():
    initial=sys.stdin.buffer.readline(150)
    assert initial.startswith(b"GO ") and initial.endswith(b"\n")
    key=initial[3:]
    for name in ("INT","TERM","HUP"):
        if hasattr(signal,"SIG"+name):
            signal.signal(getattr(signal,"SIG"+name),lambda *_a,k=name:interrupt(k))
    threading.Thread(target=reader,daemon=True).start()
    def send(marker):
        sys.stdout.buffer.write(marker+key)
        sys.stdout.buffer.flush()
    started=time.monotonic()
    send(b"BEAT ")
    assert not halt.is_set() and not (guard/"STOP").exists()
    with log.open("xb") as dest:
        command=sys.argv[3:]
        env=os.environ.copy()
        if phase in assets.READERS or phase=="cost":
            folder=Path(env.pop("CORE_OFFICIAL_INPUT")).resolve(strict=True)
            command,env=assets.command(phase,command,folder,env)
        child=sp.Popen(command,env=env,stdout=dest,stderr=sp.STDOUT,stdin=sp.DEVNULL)
        try:
            while child.poll() is None:
                if halt.is_set() or (guard/"STOP").exists():
                    raise InterruptedError()
                try: child.wait(timeout=.5)
                except sp.TimeoutExpired: send(b"BEAT ")
        except BaseException:
            interrupt("disconnect")
            drain(child)
            child.wait(timeout=1)
            raise
    rc=child.returncode
    if rc: interrupt("exit-"+str(rc))
    save(out/"exits"/(phase+".json"),dict(stage=phase,exit=rc,seconds=time.monotonic()-started,log_sha256=sha(log)))
    if rc or halt.is_set(): return 1
    send(b"EXIT 0 ")
    return 0


if __name__=="__main__":
    try:
        result=main()
    except BaseException as e:
        interrupt("adapter")
        with log.open("ab") as f: f.write(("\nadapter "+type(e).__name__+"\n").encode())
        result=1
    sys.exit(result)
