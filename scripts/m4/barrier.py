"""Coordinator verifies all three binary artefacts and persists the lock before opening."""
from base import *
import re

def validate(receipts):
    assert set(receipts)==set(HOST)
    ids=anchors()
    r=load(REG)
    for arm,rec in receipts.items():
        assert rec["anchors"]==ids and rec["arm"]==arm and rec["host"]==HOST[arm]
        assert rec["version"].startswith("cargo-core 0.2.1 (rules v0.2 default")
        assert len(rec["packages"])==5
        assert re.fullmatch("[a-f0-9]{64}",rec["exe"])
        release=rec["controls"]["v0.2.1"]
        assert release["commit"]==r["controls"]["v0.2.1"]["commit"]
        baseline=rec["controls"]["362fda9"] if arm=="windows" else release
        if arm=="windows":
            assert baseline["commit"]==r["controls"]["362fda9"]["commit"]
            assert release["rc"]!=0
        assert rec["baseline"]==baseline["exe"] and baseline["status"]=="PASS"
    assert len({rec["exe"] for rec in receipts.values()})==3
    assert receipts["windows"]["run"]==receipts["linux"]["run"]!="local"
    assert receipts["mac"]["run"]=="local"


def open_once(artifacts,control):
    assert ARM=="mac"
    accepted={}
    for arm in HOST:
        path=artifacts/arm if arm!="mac" else LOCK
        receipt=load(path/"receipt.json")
        assert receipt["exe"]==hashfile(path/("cargo-core.exe" if arm=="windows" else "cargo-core"))
        accepted[arm]=receipt
    validate(accepted)
    assert hashfile(BIN)==accepted["mac"]["exe"]
    stage=artifacts/"locked.json"
    save(stage,dict(at=now(),receipts=accepted))
    assert load(stage)["receipts"]==accepted
    print("sealed all three",hashfile(stage),flush=True)
    secret=(control/"closed").read_bytes()
    assert len(secret)==32 and sha(b"core-s:m4:1:"+secret)==load(REG)["commitment"]
    save(artifacts/"open.json",dict(locked=hashfile(stage),record=load(stage),seed=secret.hex()))


def verify(data):
    assert sha(canonical(data["record"])+b"\n")==data["locked"]
    receipts=data["record"]["receipts"]
    validate(receipts)
    assert receipts[ARM]==check_bin()
    seed=bytes.fromhex(data["seed"])
    assert len(seed)==32 and sha(b"core-s:m4:1:"+seed)==load(REG)["commitment"]
    return seed


if __name__=="__main__":
    open_once(*map(Path,sys.argv[1:]))
