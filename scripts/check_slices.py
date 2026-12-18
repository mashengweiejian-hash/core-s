"""Prove unchanged business functions in separate disposable copies, then inject faults."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from e2e import ROOT, Trial, require, swap

CASES = [
    ("file-link", "transfer", "has_separator", "separator", 7, "UNSUPPORTED_EXPRESSION",
     "2820b60b6431406a060f5c1c06ed657c89accf559f304744399bc32fdf93b1e2",
     "87381 generated", [("windows(2)", "windows(0)", "ZERO_WINDOW"),
                         (r'w == b"\r\n"', "w[2] == 10", "OUT_OF_BOUNDS")]),
    ("credit", "wallet", "net", "net", 9, "UNSUPPORTED_SLICE",
     "da37dfeeec045786d05a765b2c258781816db8df95ec97b8f9add2f03dd93871",
     "137257 generated", [("a.checked_add(n)", "Some(a + n)", "OVERFLOW")]),
]


def probe(base, project, package, name, test, roots, legacy, expected, count, faults):
    t = Trial(base / project, project, "v0.2")
    symbol = f"{package}::{name}"
    head = f"pub fn {name}("

    def digest():
        # Exact UTF-8 including braces after the Git CRLF conversion.
        body = t.src.read_text().split(head)[1].split("{", 1)[1].split("\n}", 1)[0]
        return sha256(("{" + body + "\n}").encode()).hexdigest()

    def diagnostic(report, code, reason):
        require(any(d["symbol"] == symbol and d["code"] == code and d["reason"] == reason
                    for d in report["diagnostics"]), report)

    require(digest() == expected, "original body mismatch")
    annotated = swap(t.original, head, "#[core_contracts::contract(no_alloc,no_panic)]\n" + head)
    t.src.write_bytes(annotated.encode())
    require(digest() == expected, "annotation changed body")
    entry = t.work / package / "tests" / "m2c.rs"
    require(not entry.exists(), "test entry exists")
    entry.write_bytes((ROOT / "scripts/m2c" / (test + ".rs")).read_bytes())
    reference = t.cargo("test", "--frozen", "-p", package, "--test", "m2c", "--", "--nocapture").decode()
    require(count in reference and "1 passed" in reference, reference)
    print(symbol, expected, reference, flush=True)
    old = t.core("check", rc=2)
    diagnostic(old, "UNKNOWN", legacy)
    t.rules = "v0.3"
    proof = t.core("check")
    require(proof["coverage"] == dict(roots=roots, checked=roots, unknown=0), proof)
    require(proof == t.core("check", "--cold"), "original cold mismatch")
    query = t.core("query", symbol, "--snapshot", proof["snapshot"])["result"]
    exits = {"Some", "None"} if test == "net" else {"normal"}
    require(query["evidence"] == "verified" and {e["exit"] for e in query["exits"]} == exits, query)
    results = {}
    for old_expr, new_expr, reason in faults:
        t.src.write_bytes(swap(annotated, old_expr, new_expr).encode())
        t.cargo("check", "--workspace", "--frozen")
        failure = t.core("check", rc=1)
        diagnostic(failure, "PANIC", reason)
        require(failure == t.core("check", "--cold", rc=1), reason)
        require(t.core("query", symbol, "--snapshot", proof["snapshot"], rc=2)["status"] == "STALE", reason)
        results[reason] = failure
        t.src.write_bytes(annotated.encode())
        require(digest() == expected and t.core("check") == proof, "restore mismatch")
    print(symbol, legacy, "-> PASS", roots, "injected PANIC", list(results), flush=True)
    return dict(body=expected, reference=reference, stable=old, proof=proof, query=query, injected=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        evidence = {c[2]: probe(Path(folder).resolve(), *c) for c in CASES}
    if args.evidence:
        with args.evidence.open("x", encoding="utf-8") as out:
            json.dump(evidence, out, indent=2)
