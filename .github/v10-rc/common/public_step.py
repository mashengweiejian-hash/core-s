"""Supervise this host only. A failed stage stops its own process tree."""
import hashlib
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import threading
import time
from diagnostics import public

def main(label,cmd):
    public()
    if label!="suite":
        child=sp.run(cmd,stdout=sp.PIPE,stderr=sp.STDOUT)
        if child.returncode:
            frames=re.findall(rb'File ".*?([^/\\"]+\.py)", line (\d+)',child.stdout)
            for line in child.stdout.splitlines():
                if label=="build" and re.fullmatch(rb"G0-ASSET (manifest|native|source|seal) [a-z-]{1,24} (None|[1-5][0-9]{2})",line):
                    print(line.decode("ascii"),flush=True)
            print("failed",label,child.returncode,[(n.decode("ascii","replace"),int(i)) for n,i in frames[-6:]])
        return child.returncode
    workspace=Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    guard=workspace/"isolated/observations"
    work=workspace/"work"
    sys.path.insert(0,str(workspace/"product/scripts/rc_guard"))
    import control
    digest=hashlib.sha256((work/"seal/seal.json").read_bytes()).hexdigest()
    def pulse():
        assert hashlib.sha256((work/"seal/seal.json").read_bytes()).hexdigest()==digest
        (work/"lease").touch()

    pulse()
    assert not guard.exists()
    done=threading.Event()
    def shutdown(*_):
        if guard.exists():
            control.stop(guard,"link","interrupt")
        done.set()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,shutdown)
    def track():
        start=time.monotonic()
        try:
            while not done.wait(5):
                if guard.exists() and (guard/"STOP").exists():
                    return
                if time.monotonic()-start>55:
                    assert time.time()-(guard/"pulse").stat().st_mtime<50
                pulse()
        except BaseException:
            if guard.exists():
                control.stop(guard,"link","loss")
            done.set()
    thread=threading.Thread(target=track,daemon=True)
    thread.start()
    with sp.Popen(cmd,stdout=sp.PIPE,stderr=sp.STDOUT) as child:
        def log():
            for line in child.stdout:
                if re.fullmatch(rb"(linux|win32) [a-zA-Z0-9_-]+ (start|exit|PASS|HOLD) [0-9.]+",line.strip()):
                    print(line.strip().decode(),flush=True)
                else:
                    for path,num in re.findall(rb'File ".*?([^/\\"]+\.py)", line (\d+)',line):
                        print("frame",path.decode("ascii","replace"),int(num),flush=True)
        output=threading.Thread(target=log)
        output.start()
        while child.poll() is None:
            if done.wait(.25):
                shutdown()
                try:
                    child.wait(timeout=15)
                except sp.TimeoutExpired:
                    child.terminate()
                break
        failed=done.is_set()
        done.set()
        output.join(timeout=10)
    assert not failed and not (guard/"STOP").exists() and (guard/"result.json").is_file()
    return child.returncode

if __name__=="__main__":
    sys.exit(main(sys.argv[1],sys.argv[2:]))
