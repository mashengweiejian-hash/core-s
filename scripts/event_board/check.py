"""Offline v1.0 acceptance. Use only the temporary editor and locked public board."""
from pathlib import Path
import os
import re
import sys
import tempfile
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent/"vscode"))
sys.path.insert(0, str(HERE.parents[1]/"skills/core-rust/scripts"))
import editor as desktop
import os_readonly
from board import PREFIX, TARGETS, sha, encode
from trial import Board, emit, preflight
import pairs


def local(q,report,changes):
    # Feed authenticated input bytes only. No disk reads inside the adapter.
    active=False
    calls=[]
    def observe(event,args):
        if active and (event=="open" or event.startswith(("os.","socket.","subprocess.","shutil.","ctypes."))):
            calls.append(event)
            raise RuntimeError("read-only invariant")
    sys.addaudithook(observe)

    for t,tag in TARGETS.items():
        saved=next(ev for phase in report["phases"] for ev in phase["events"]
                   if ev.get("target")==t and ev["step"]=="saved")
        doc=q.docs[t,"saved"]
        assert saved["snapshot"]==doc["snapshot"] and saved["input"]==sha(q.src.read_bytes())
        state={k:saved[k] for k in ("snapshot","epoch","generation","version","status")}
        name=PREFIX+"dispatch"
        scope=doc["coverage"]["scope"]
        acl=dict(scope=scope,symbols=[name,PREFIX+"front"],target=t,boundaries=["spin-"+tag])
        pair=dict(base=q.commits["saved"],head=q.commits["locked"])
        def probe(*,body=doc,policy=acl,s=state,symbol=name,method="query",code=2,
                  now=None,late=False,damaged=False,display=True):
            nonlocal active
            wire,permit=encode(body),encode(policy)
            stamp=dict(scope=scope,state=s,symbol=symbol,method=method,policy_epoch=1,rules="v1.0",target=t,
                       symbols=[name,PREFIX+"front"],boundaries=["spin-"+tag] if display else [],
                       trusted=True,connected=True,exit=code,receipt_sha256=sha(wire),policy_sha256=sha(permit))
            live=dict(stamp,**(now or {}))
            seq=iter([stamp if late else live,live])
            try:
                active=True
                out=os_readonly.read(method,symbol,published=stamp,current=lambda:next(seq),policy=permit,
                                        wire=wire+b" " if damaged else wire,returncode=code,rules="v1.0")
                if out["status"] in ("FOUND", "REGRESSION"):
                    assert next(seq,None) is None
                return out
            finally:
                active=False
        granted=probe()
        assert granted["grade"]=="TRUSTED (T)" and granted["boundaries"]==acl["boundaries"]
        assert probe(symbol=PREFIX+"front")["grade"]=="PROVED (V)"
        assert probe(policy=dict(acl,boundaries=[]))["status"]=="DENIED"
        assert probe(display=False)["status"]=="DENIED"
        assert probe(damaged=True)["status"]=="DENIED"
        assert probe(now=dict(connected=False))["status"]=="DENIED"
        assert probe(now=dict(target=next(k for k in TARGETS if k!=t)),late=True)["status"]=="STALE"
        unknown=q.docs[t,"opaque"]
        # Separate authenticated cold publication. Never reuse the saved view for an unknown root.
        opaque=dict(state,snapshot=unknown["snapshot"],status=unknown["status"],epoch="cold",generation=1)
        denied=[probe(now=dict(state=dict(state,status="DRAFT"))),
                probe(now=dict(state=dict(state,generation=state["generation"]+2))),
                probe(body=unknown,s=opaque,symbol=PREFIX+"front"),
                probe(policy=dict(acl,symbols=[])),probe(now=dict(policy_epoch=2),late=True)]
        states=[granted["status"]]+[r["status"] for r in denied]
        assert states==["FOUND","DRAFT","STALE","UNKNOWN","DENIED","STALE"]
        assert all(set(r)<=set(("status","rules","schema","target","scope")) for r in denied)
        filtered=dict(changes[t],scope=scope,target=t,rules="v1.0",pair=pair,includes_uncommitted=False,l2_executed=False)
        diff=probe(body=filtered,method="diff",symbol=None,code=1,s=pair)
        assert diff["changes"]==[[PREFIX+"front","VERIFIED_TO_TRUSTED"]]
        assert probe(now=dict(trusted=False),late=True)["status"]=="DENIED"
        assert probe(now=dict(connected=False),late=True)["status"]=="DENIED"
        assert probe(now=dict(scope=dict(scope,features=[])),late=True)["status"]=="STALE"
        assert probe(policy=dict(acl,scope=dict(scope,workspace_complete=True)))["status"]=="DENIED"
        assert probe(symbol=PREFIX+"peek")["status"]=="DENIED"
        for case in ("endian","copy","bounds","locked","lost","off","denied"):
            event=q.docs[t,case]
            live_state=dict(state,snapshot=event["snapshot"],status=event["status"])
            response=probe(body=event,s=live_state,code=event["strict_exit_code"])
            expected={"endian":"REJECT","copy":"REJECT","bounds":"REJECT","off":"DENIED",
                      "denied":"UNKNOWN"}.get(case,"FOUND")
            assert response["status"]==expected
        assert not calls
        emit("readonly",target=t,states=states,receipt=sha(encode(doc)),snapshot=saved["snapshot"],
             pair=pair,filtered=sha(encode(filtered)),outputs=sha(encode([granted,denied,diff])),
             external=0,io=0,l2=False,variants=9,checks=2,late_denied=True)


def main(base, bundle):
    assert __debug__ and os.environ["CARGO_NET_OFFLINE"] == "true"
    files = preflight()
    from readiness import inspect
    from trial import LOCK
    inspect(LOCK, emit)
    samples = [Board(base/str(i)) for i in (1, 2)]
    q, second = samples
    assert q.tool == second.tool and q.commits == second.commits
    first = q.score(1, files)
    assert second.score(2, files) == first
    changes = pairs.check(q)
    profile = base/"desktop"
    profile.mkdir(mode=0o700)
    report = desktop.exercise(profile, bundle, q)
    assert report["cli_sha256"] == q.tool
    emit("editor",host=report["host"],vsix=report["vsix"],editor=report["editor"],
         build=report["commit"],archive=report["editor_sha256"],cli=report["cli_sha256"],
         untrusted=report["untrusted_launches"],writes=report["unauthorized_writes"],exits=report["exits"])
    for phase in report["phases"]:
        for event in phase["events"]:
            emit("trace",phase=phase["phase"],trusted=phase["trusted"],event=event)
    local(q,report,changes)
    emit("complete",targets=3,entries=4,matrix=162,roots=156,rounds=2,private_inputs=0)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    try:
        with tempfile.TemporaryDirectory(prefix="os-") as tmp:
            main(Path(tmp).resolve(),Path(sys.argv[1]).resolve(strict=True))
    except Exception as err:
        frames=traceback.extract_tb(err.__traceback__)
        where=" ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-5:])
        label=str(err) if re.fullmatch("[A-Za-z0-9_ -]{1,96}",str(err)) else type(err).__name__
        raise SystemExit(f"G4 failed {where} {label}") from None
