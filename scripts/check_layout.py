"""G2. Cold L1 on immutable C roots; controls and host executions never score."""
from collections import Counter
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile

from check_bare import Trial, ARM, X86, ATTR, NO, invoke, sha

FIXTURE = Path(__file__).with_name("g2") / "roots.json"
ORIGINAL = "b9340762a910324978b7448544f174b348af8a79799aedbe9e8e841c44492ec3"
TARGETS = {"host": None, "arm": ARM, "x86": X86}
REQUIRED = set("A01 A06 A07 A08 A09 R09 I03 I10".split())
ADVANCED = {"R04", "R05"}
DEFERRED = set("W08 W09 W10 R07 R08 R10 I04 I09".split())
WITNESSES = {"A04": "&[],0", "W04": "64", "W07": "u64::MAX", "R01": "usize::MAX",
             "I08": "&[255]", "W10": "u128::MAX"}
STATES = {"PASS": ("V", 0), "UNKNOWN": ("U", 2), "REJECT": ("F", 1)}


def emit(case, **fields):
    print("G2-RECORD", json.dumps(dict(case=case, **fields), sort_keys=True, separators=(",", ":")), flush=True)


def digest(source):
    return hashlib.sha256(source.encode()).hexdigest()


def corpus():
    assert sha(FIXTURE) == ORIGINAL
    items = json.loads(FIXTURE.read_bytes())
    assert len(items) == 40
    roots = {r["id"]: r for r in items}
    assert set(roots) == {f"{group}{n:02}" for group in "AIRW" for n in range(1, 11)}
    assert all(r["sha256"] == digest(r["source"]) for r in items)
    assert {k for k, r in roots.items() if r["baseline"] == "UNKNOWN"} == REQUIRED | ADVANCED | DEFERRED
    assert {k for k, r in roots.items() if r["baseline"] == "REJECT"} == WITNESSES.keys() - {"W10"}
    assert sum(r["baseline"] == "PASS" for r in items) == 17
    return roots


def controls():
    # Names and layouts deliberately differ from the scored inputs.
    queue = "pub struct Queue { data:[u16;4], read:usize, write:usize }\n"
    for name, want, body in [
        ("A01-ends", "V", "()->u16 {let b=[1u16;5]; b[0]+b[4]}"),
        ("A01-length", "F", "(n:usize)->u8 {let b=[3u8;5]; if n<=5 {b[n]} else {0}}"),
        ("A01-empty", "F", "(n:usize)->u8 {let b=[3u8;0]; b[n]}"),
        ("A01-width", "F", "()->u8 {let b=[255u8;2]; b[0]+1}"),
        ("A06-rectangle", "V", "(i:usize,j:usize)->u16 {let b=[[2u16;3];2]; if i<2 && j<3 {b[i][j]} else {0}}"),
        ("A06-row", "F", "(i:usize)->u8 {let b=[[0u8;3];2]; b[i][0]}"),
        ("A06-column", "F", "(j:usize)->u8 {let b=[[0u8;3];2]; b[1][j]}"),
        ("A06-zero-eval", "F", "(x:u8) {let _b=[[x+1;0];0];}"),
        ("A06-once", "V", "() {let mut x=254u8; let _b=[[{x+=1;x};3];2]; if x!=255 {panic!()}}"),
        ("A07-rectangle", "V", "(b:&[[u16;2];3],i:usize,j:usize)->u16 {if i<3 && j<2 {b[i][j]} else {0}}"),
        ("A07-row", "F", "(b:&[[u8;3];2],i:usize)->u8 {b[i][2]}"),
        ("A07-column", "F", "(b:&[[u8;3];2],j:usize)->u8 {b[1][j]}"),
        ("A08-order", "V", "() {let mut x=0u8; let b=[[{x=1;x},x],[{x=2;x},x]]; if b[0][1]!=1 || b[1][1]!=2 {panic!()}}"),
        ("A08-first-fault", "F", "(x:u8)->u8 {let b=[[x+1,0],[1,2]]; b[1][1]}"),
        ("A08-width", "F", "()->u8 {let b=[[1u8,2],[3,255]]; b[1][1]+1}"),
        ("A09-both", "V", "(bits:&[bool])->bool {if bits.len()>=2 {bits[0] && !bits[1]} else {false}}"),
        ("A09-distinct", "F", "(bits:&[bool]) {if bits.len()>=2 && bits[0] && !bits[1] {panic!()}}"),
        ("A09-length", "F", "(bits:&[bool])->bool {bits[bits.len()]}"),
        ("R09-ends", "V", "(b:&mut [u64;5]) {b[0]=1; b[4]=2; if b[0]!=1 || b[4]!=2 {panic!()}}"),
        ("R09-length", "F", "(b:&mut [u64;5],i:usize) {if i<=5 {b[i]=0;}}"),
        ("R09-zero", "F", "(b:&mut [u64;0],i:usize) {b[i]=0;}"),
        ("R09-alias", "F", "(b:&mut [u64;5],i:usize,j:usize)->u64 {if i<5 && j<5 && b[i]==0 {b[j]=u64::MAX; b[i]+1} else {0}}"),
        ("R09-loan", "F", "(b:&mut [u64;5])->u64 {b[0]=0; let p=&mut b[0]; *p=u64::MAX; b[0]+1}"),
        ("R09-escape", "U", "(b:&mut [u64;5])->&mut u64 {&mut b[0]}"),
        ("I03-match", "V", "(b:&[u16])->bool {let mut k=b.iter(); while let Some(z)=k.next(){if *z>9 {return false}} true}"),
        ("I03-effect", "U", "(b:&[u8])->bool {let mut k=b.iter(); let mut n=0u8; while let Some(z)=k.next(){n+=1;if *z==0{return true;}}false}"),
        ("I03-double-next", "U", "(b:&[u8]) {let mut k=b.iter(); while let Some(_z)=k.next(){let _v=k.next();}}"),
        ("I03-fallible", "U", "(b:&[u8])->bool {let mut k=b.iter(); while let Some(z)=k.next(){if *z+1==1{return true}}false}"),
        ("I10-range", "V", "(b:&[u16])->bool {b.iter().rev().any(|z|*z>=7 && *z<9)}"),
        ("I10-effect", "U", "(b:&[u8])->bool {let mut n=0u8; b.iter().rev().any(|z|{n+=1;*z==0})}"),
        ("I10-fallible", "U", "(b:&[u8])->bool {b.iter().rev().any(|z|*z+1==1)}"),
        ("R04-first-last", "V", "(b:&Queue)->u16 {if b.read<4 {b.data[b.read]} else {b.data[3]}}"),
        ("R04-length", "F", "(b:&Queue)->u16 {if b.read<=4 {b.data[b.read]} else {0}}"),
        ("R04-wrong-field", "F", "(b:&Queue)->u16 {if b.read<4 {b.data[b.write]} else {0}}"),
        ("R05-write", "V", "(b:&mut Queue) {if b.write<4 {let i=b.write; b.data[i]=4; b.write=0; if b.data[i]!=4 || b.write!=0 {panic!()}}}"),
        ("R05-length", "F", "(b:&mut Queue) {if b.write<=4 {b.data[b.write]=0;}}"),
        ("R05-stale-slot", "F", "(b:&mut Queue)->u16 {if b.write<4 && b.data[b.write]==0 {b.data[b.write]=u16::MAX; b.data[b.write]+1} else {0}}"),
        ("R05-stale-index", "F", "(b:&mut Queue) {if b.write<4 {b.data[b.write]=1;b.write=4;b.data[b.write]=2;}}"),
        ("R05-unpaired", "U", "(b:&mut Queue) {b.write=0;}"),
        ("R05-copy", "U", "(b:&mut Queue)->u16 {let c=b.data; b.data[0]=9; c[0]}"),
        ("size-words", "V", "() {if core::mem::size_of::<usize>()!=8 || core::mem::size_of::<isize>()!=8 {panic!()}}"),
        ("size-wrong", "F", "() {if core::mem::size_of::<isize>()==8 {panic!()}}"),
    ]:
        pre = queue if name.startswith(("R04-", "R05-")) else ""
        yield name, want, NO + pre + ATTR + "pub fn verify" + body + "\n"


def oracle(trial, roots):
    # Only the host runs this independent behavioral check. Keep each original
    # function intact, moving the shared crate attribute to the outer crate.
    parts = [NO, '#[cfg(not(panic = "unwind"))] compile_error!("host unwind required");\n']
    for key, args in WITNESSES.items():
        message = {"A04": "index out of bounds", "W04": "shift left"}.get(key, "add with overflow")
        parts += [f'mod {key.lower()} {{\n', roots[key]["source"].removeprefix(NO),
                  f'#[test] #[should_panic(expected="{message}")] fn witness() {{probe({args});}}\n}}\n']
    for key, check in {
        "R04": """for h in [0,7,8,usize::MAX] {
            let q=Ring{slots:[1,2,3,4,5,6,7,8],head:h,tail:h};
            assert_eq!(probe(&q),if h<8 {q.slots[h]} else {0});
        }""",
        "R05": """for h in [0,1,2,3,4,5,6,7,8,usize::MAX] {
            for t in [0,1,2,3,4,5,6,7,8,usize::MAX] {
                let mut q=Ring{slots:[9;8],head:h,tail:t};
                let mut expected=q.slots;
                let next=if t<8 {(t+1)%8} else {t};
                let ok=t<8 && next!=h;
                if ok {expected[t]=255;}
                assert_eq!(probe(&mut q,255),ok);
                assert_eq!((q.slots,q.head,q.tail),(expected,h,if ok {next} else {t}));
            }
        }""",
        "R09": """for n in [0,7,8,usize::MAX] {
            let mut a=[1;8];let mut b=a;if n<8 {b[n]=u64::MAX;}
            assert_eq!(probe(&mut a,n,u64::MAX),n<8);assert_eq!(a,b);
        }""",
        "I03": "for a in [&[][..],&[0,1],&[1,0],&[1,1],&[1,1,1,0]] {assert_eq!(probe(a),a.contains(&0));}",
        "I10": """for a in [&[][..],&[0,1],&[1,0],&[1,1],&[1,1,1,0]] {
            let mut visits=0;let found=a.iter().rev().any(|x|{visits+=1;*x==0});
            assert_eq!(visits,a.iter().rposition(|x|*x==0).map_or(a.len(),|i|a.len()-i));
            assert_eq!(probe(a),found);
        }""",
    }.items():
        parts += [f'mod {key.lower()} {{\n', roots[key]["source"].removeprefix(NO),
                  '#[test] fn behavior(){' + check + '}}\n']
    trial.source("".join(parts))
    out = invoke(["cargo", "test", "--frozen", "--lib"], trial.app, trial.env)
    assert b"11 passed; 0 failed" in out
    emit("oracle", target="host", panic="unwind", witnesses=sorted(WITNESSES), queue_pairs=100,
         tests=11, source=sha(trial.src), log=hashlib.sha256(out).hexdigest())


def measure(trial, target, group, key, src, expected, reason=None):
    trial.source(src)
    assert sha(trial.src) == digest(src)
    cmd = [trial.cli, "check", "--rules", "v0.8", "--json", "--cold", "--stats",
           "--no-suggestions", "--schema", "core.agent.v3"]
    if target:
        cmd += ["--target", target]
    p = subprocess.run(cmd, cwd=trial.app, env=trial.env, capture_output=True, timeout=180)
    assert not p.stderr and p.stdout, (key, p.returncode)
    doc = json.loads(p.stdout)
    from check_semantics import facts as outcome
    ref = subprocess.run([trial.reference, *cmd[1:]], cwd=trial.app, env=trial.env,
                         capture_output=True, timeout=180)
    assert not ref.stderr and outcome(ref, json.loads(ref.stdout)) == outcome(p, doc), (target, key)
    issues = [d for d in doc["diagnostics"] if d["severity"] != "warning"]
    facts = [(d["reason"], d["code"]) for d in issues]
    assert doc["status"] in STATES, (key, doc["status"], facts)
    state, rc = STATES[doc["status"]]
    assert p.returncode == doc["strict_exit_code"] == doc["effective_exit_code"] == rc
    assert doc["rules"] == "v0.8" and doc["schema"] == "core.agent.v3"
    cov = doc["coverage"]
    assert cov["complete"] and cov["R"] == cov[state] == 1 and not cov["T"], (key, cov, facts)
    assert set(doc["roots"]) == {"meter::" + ("probe" if group == "root" else "verify")}
    assert doc["cache"]["read"] == "cold" and not doc["cache"]["reused"]
    if target:
        platform = doc["platform"]
        assert (platform["triple"], platform["panic"], platform["overflow_checks"],
                platform["pointer_width"], platform["endian"]) == (target, "abort", True, 64, "little")
        assert not doc["l2"]["executed"] and platform["target_units"] == ["meter"]
        assert {"core_contracts", "core_spec"} <= set(platform["host_sdk"])
    else:
        assert not doc.get("platform")
    if state == "F":
        assert any(d["level"] == "L1" and d["code"] == "PANIC" and d["path"]
                   and (not reason or d["reason"] == reason) for d in issues), (key, facts)
    if state == "V":
        assert not issues
    emit(group, id=key, target=target or "host", source=digest(src), expected=expected, state=state,
         rc=rc, path=issues[0]["path"] if issues else list(doc["roots"]),
         reasons=[d["reason"] for d in issues], snapshot=doc["snapshot"],
         platform=digest(json.dumps(doc.get("platform"), sort_keys=True)), cold=True, trusted=cov["T"])
    assert state != "V" or expected == "V", (key, "false pass")
    return state


def score(trial, roots, target):
    counts, errors = Counter(), []
    for key, entry in roots.items():
        expected = "V" if key in REQUIRED | ADVANCED else STATES[entry["baseline"]][0]
        state = measure(trial, target, "root", key, entry["source"], expected,
                        entry["reason"] if expected == "F" else None)
        counts[state] += 1
        if state != expected:
            errors.append(key)
    pairs = list(controls())
    assert len({k for k, _, _ in pairs}) == len(pairs)
    for key, expected, src in pairs:
        if measure(trial, target, "control", key, src, expected) != expected:
            errors.append(key)
    assert not errors and counts == {"V": 27, "F": 5, "U": 8}, (errors, counts)
    emit("score", target=target or "host", counts=counts, denominator=40, official=40, decided=counts["V"] + counts["F"],
         controls=len(pairs), corpus=ORIGINAL, profile="dev", overflow_checks=True)


def main(mode):
    assert __debug__ and os.environ.get("CARGO_NET_OFFLINE") == "true"
    roots = corpus()
    with tempfile.TemporaryDirectory() as temp:
        from check_sdk import archived_inputs
        from published import published
        trial = Trial(Path(temp).resolve())
        trial.reference = published(Path(temp).resolve())
        archived_inputs(trial.app)
        assert not any(k.startswith("CARGO_PROFILE_") for k in trial.env)
        assert "[profile." not in trial.manifest.read_text()
        for target in TARGETS.values() if mode == "all" else [TARGETS[mode]]:
            if target is None:
                oracle(trial, roots)
            score(trial, roots, target)
        emit("complete", mode=mode)


if __name__ == "__main__":
    main(sys.argv[1])
