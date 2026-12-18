"""M2b development target. Stage outside the repo, never rewrite the example."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
import tempfile

from e2e import ROOT, Trial, require, swap

SYMBOL = "wallet::top_up"
BODY = "857c8e76f6561edd27242139c0be70c07cc901041f7b8e6ce2a8098c3e26e93d"
ENTRY = """#[core_contracts::entry(top_up)]
#[core_contracts::contract(no_alloc,no_panic,ensures(on_err,unchanged(account)))]
"""


def digest(src):
    # Compare the original UTF-8 body with braces, normalizing Git CRLF.
    body = src.split("pub fn top_up(", 1)[1].split("{", 1)[1].split("\n}", 1)[0]
    return sha256(("{"+body+"\n}").encode()).hexdigest()


def probe(base, evidence=None):
    t = Trial(base, "credit", "v0.2")
    t.symbol = SYMBOL
    actual = swap(t.original, "pub fn top_up(", ENTRY + "pub fn top_up(")
    require(digest(actual) == digest(t.original) == BODY, "top_up body changed")
    t.src.write_bytes(actual.encode())
    adapter = t.work / "wallet/tests/core_verify.rs"
    adapter.write_bytes((ROOT / "scripts/m2b/top_up.rs").read_bytes())
    print("top_up original", BODY, flush=True)
    result = t.cargo("test", "--release", "--frozen", "-p", "wallet", "--test",
                     "core_verify", "--", "--wide-reference").decode()
    print(result, flush=True)
    require("4294967295 zero deltas: [54, 42, 6]" in result, result)
    old = t.core("check", rc=2)
    require(any(d["symbol"] == SYMBOL and d["reason"] == "ERROR_CONVERSION"
                for d in old["diagnostics"]), old)
    require(t.verify(2)["l2"]["status"] == "NOT_RUN", "L1 did not block L2")
    t.rules = "v0.3"
    proof = t.core("check")
    require(proof["coverage"] == {"roots": 9, "checked": 9, "unknown": 0}, proof)
    require(t.core("check", "--cold") == proof, "cold result")
    query = t.core("query", SYMBOL, "--snapshot", proof["snapshot"])["result"]
    require(query["evidence"] == "verified" and {e["exit"] for e in query["exits"]}
            == {"Ok", "Err"}, query)
    clean = t.verify()
    require(clean["status"] == "BOUNDED_PASS" and clean["l2"]["attempts"] == 514, clean)
    # In a separate fault state only, post the revision before testing the limit.
    first = "    let limit = account.limit.checked_add(delta).ok_or(5)?;"
    rev = "    let revision = account.revision.checked_add(1).ok_or(5)?;"
    write = "    account.revision = revision;"
    broken = swap(actual, rev+"\n", "")
    broken = swap(broken, write+"\n    Ok(())\n}\n\npub fn snapshot", "    Ok(())\n}\n\npub fn snapshot")
    t.src.write_bytes(swap(broken, first, rev+"\n"+write+"\n"+first).encode())
    bad = t.verify(1)
    require(bad["l1"]["status"] == "PASS" and bad["status"] == "COUNTEREXAMPLE", bad)
    ce = bad["l2"]["counterexample"]
    case = bad["l2"]["ce_id"]
    fail = ce["minimal"]["failure"]
    root = fail["root"]
    print("top_up injected", case, root, ce["minimal"]["sequence"], flush=True)
    require(ce["shrink"]["confirmed"] and ce["shrink"]["shortlex_minimum"]
            and root == ce["original"]["failure"]["root"] and root["code"] == root["expected_code"] == 5
            and root["exit"] == "on_err" and "unchanged" in root["rule"] and root["fields"] == ["/3"]
            and ce["minimal"]["sequence"] == [{"op": 0, "args": [1]}, {"op": 0, "args": [4294967295]}], ce)
    require(t.core("replay", case, rc=1)["l2"]["reproduced"], "missed reproduction")
    t.src.write_bytes(actual.encode())
    require(digest(t.src.read_text()) == BODY, "restored body")
    replay = t.core("replay", case)
    require(replay["status"] == "BOUNDED_PASS" and replay["l2"]["ce_id"] == case, replay)
    final = t.verify()
    require(final["status"] == "BOUNDED_PASS" and final["l2"]["attempts"] == 514, final)
    if evidence:
        with evidence.open("x",encoding="utf-8") as out:
            json.dump(dict(body=BODY, reference=result, stable=old, proof=proof,
                           query=query, clean=clean, defect=bad, replay=replay, repaired=final),out,indent=2)
    print("top_up PASS L1 9/9, L2 514, same cause, repaired replay, L2 514", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as d:
        probe(Path(d).resolve(), options.evidence)
