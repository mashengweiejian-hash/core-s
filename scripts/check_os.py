"""G4 on one source tree. Public data only. Always run in an isolated profile."""
from pathlib import Path
import os
import re
import sys
import tempfile
import traceback

from check_lsp import editor
from g4.fixture import Queue, frozen, emit
from g4.source import TARGETS, PREFIX, sha, encode
from g4 import pr

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/"vscode"))
import editor as desktop
sys.path.insert(0,str(HERE.parent/"skills/core-rust/scripts"))
import os_readonly


def old_client(q):
    with editor(q.base,q.env,q.app,receipts=False) as ed:
        uri=q.app.as_uri()
        t=next(iter(TARGETS))
        ed.send(id=ed.trust.pop(uri),result=dict(uri=uri,trusted=True,rules="v0.8",target=t,
                                                 display_target=t,evidence="core.agent.v3"))
        ed.expect(q.app,"RESTRICTED")
        ed.sync()
        assert not ed.diagnostics
    emit("legacy_client",rejected=True)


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
        name=PREFIX+"dequeue"
        acl=dict(symbols=[name,PREFIX+"front"],target=t,boundaries=["spin-"+tag])
        pair=dict(base=q.commits["saved"],head=q.commits["locked"])
        def probe(*,body=doc,policy=acl,s=state,symbol=name,method="query",code=2,
                  now=None,late=False,damaged=False):
            nonlocal active
            wire,permit=encode(body),encode(policy)
            stamp=dict(state=s,symbol=symbol,method=method,policy_epoch=1,rules="v0.8",target=t,
                       symbols=[name,PREFIX+"front"],boundaries=["spin-"+tag],
                       trusted=True,connected=True,exit=code,receipt_sha256=sha(wire),policy_sha256=sha(permit))
            live=dict(stamp,**(now or {}))
            seq=iter([stamp if late else live,live])
            try:
                active=True
                return os_readonly.read(method,symbol,published=stamp,current=lambda:next(seq),policy=permit,
                                        wire=wire+b" " if damaged else wire,returncode=code,rules="v0.8")
            finally:
                active=False
        granted=probe()
        assert granted["grade"]=="TRUSTED (T)" and granted["boundaries"]==acl["boundaries"]
        assert probe(symbol=PREFIX+"front")["grade"]=="PROVED (V)"
        assert probe(policy=dict(acl,boundaries=[]))["status"]=="DENIED"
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
        filtered=dict(changes[t],target=t,rules="v0.8",pair=pair,includes_uncommitted=False,l2_executed=False)
        diff=probe(body=filtered,method="diff",symbol=None,code=1,s=pair)
        assert diff["changes"]==[[PREFIX+"front","VERIFIED_TO_TRUSTED"]]
        assert not calls
        emit("readonly",target=t,states=states,receipt=sha(encode(doc)),snapshot=saved["snapshot"],
             pair=pair,filtered=sha(encode(filtered)),outputs=sha(encode([granted,denied,diff])),
             external=0,io=0,l2=False)


def main(base,bundle):
    assert __debug__ and os.environ["CARGO_NET_OFFLINE"]=="true"
    frozen()
    q=Queue(base)
    q.upstream()
    q.revisions()
    for t in TARGETS:
        for command in ("check","build"):
            q.build(t,command)
    from published import published
    candidate = q.cli
    q.cli = published(base)
    q.review()
    q.rounds()
    emit("official_matrix", rows=80, rounds=2, rules="v0.8")
    q.cli = candidate
    q.docs.clear()
    q.pins.clear()
    q.review()
    q.rounds()
    old_client(q)
    changes=pr.check(q)
    q.controls()
    profile=base/"desktop"
    profile.mkdir(mode=0o700)
    report=desktop.exercise(profile,bundle,q)
    emit("editor",host=report["host"],vsix=report["vsix"],editor=report["editor"],
         build=report["commit"],archive=report["editor_sha256"],cli=report["cli_sha256"],
         untrusted=report["untrusted_launches"],writes=report["unauthorized_writes"],exits=report["exits"])
    for phase in report["phases"]:
        emit("trace",phase=phase["phase"],trusted=phase["trusted"],events=phase["events"])
    local(q,report,changes)
    emit("complete",targets=2,matrix=80,rounds=2,private_inputs=0)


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
