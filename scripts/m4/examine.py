"""Use the original receipts. Fail closed. No retry or resume of a test."""
from base import *
import barrier
import trial
import history
import cost
import threading
import traceback
import base64


def coordinate():
    if ARM=="mac":
        return load(Path(sys.argv[1]))
    # Only the barrier can see the read-only runner credential.
    auth=dict(os.environ,GH_TOKEN=os.environ.pop("GH_TOKEN"))
    repo=os.environ["GITHUB_REPOSITORY"]
    prefix="repos/"+repo+"/"
    ref="?ref=dev%2Fv0.3-m4"
    def get(api):
        try:
            p=subprocess.run(["gh","api",prefix+api],env=auth,capture_output=True,timeout=25)
            if p.returncode==0:
                return json.loads(p.stdout)
            if b"404" in p.stderr:
                return {}
        except (ValueError,subprocess.TimeoutExpired):
            pass
        return None
    def watch():
        last=time.monotonic()
        while True:
            state=get("actions/runs/"+os.environ["GITHUB_RUN_ID"]+"/jobs")
            stop=get("contents/scripts/m4/stop.json"+ref)
            if state and stop is not None:
                last=time.monotonic()
            if stop or (state and any(job.get("conclusion") in ("failure","timed_out","cancelled")
                                      or any(step.get("conclusion")=="failure" for step in job.get("steps",[]))
                                      for job in state["jobs"])) or time.monotonic()-last>300:
                (HOME/"STOP").touch()
                return
            time.sleep(16)
    threading.Thread(target=watch,daemon=True).start()
    deadline=time.monotonic()+4200
    while time.monotonic()<deadline:
        alive()
        row=get("contents/scripts/m4/open.json"+ref)
        if row:
            return json.loads(base64.b64decode(row["content"]))
        time.sleep(12)
    raise TimeoutError("opening not received")


def main():
    assert os.environ.get("GITHUB_RUN_ATTEMPT","1")=="1"
    assert not (HOME/"started").exists()
    os.environ["PATH"]=str(BIN.parent)+os.pathsep+os.environ["PATH"]
    os.environ.pop("CARGO_TARGET_DIR",None)
    stage="barrier"
    completed=False
    try:
        receipt=check_bin()
        event("waiting",arm=ARM)
        opening=coordinate()
        seed=barrier.verify(opening)
        alive()
        (HOME/"started").touch(exist_ok=False)
        save(OUT/"opening.json",opening)
        assert receipt["rustc"]==output("rustc","-Vv") and receipt["cargo"]==output("cargo","-V")
        event("before",exe=hashfile(BIN))
        stage="matrix"
        trial.execute(seed)
        check_bin()
        stage="history"
        history.execute()
        check_bin()
        stage="cost"
        cost.execute()
        assert anchors()==receipt["anchors"]
        check_bin()
        completed=True
    except BaseException:
        (HOME/"STOP").touch()
        (OUT/"error.txt").write_text(traceback.format_exc(),encoding="utf8")
        event("HOLD",stage=stage)
        raise
    finally:
        actual=hashfile(BIN)
        expected=load(LOCK/"receipt.json")["exe"]
        event("after",exe=actual,unaltered=actual==expected)
        save(OUT/"verdict.json",dict(complete=completed and actual==expected,stage=stage,arm=ARM,
                  before=expected,after=actual,baseline=hashfile(OLD),at=now()))
        save(OUT/"manifest.json",{p.relative_to(OUT).as_posix():hashfile(p)
             for p in sorted(OUT.rglob("*")) if p.is_file()})
        assert actual==expected


if __name__=="__main__":
    main()
