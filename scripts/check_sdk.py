#!/usr/bin/env python3
"""Independent consumer checks for SDK identity, rule selection and the public JSON view."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from e2e import ROOT, Trial, require


def check():
    with tempfile.TemporaryDirectory(prefix="sdk-test-") as tmp:
        parent = Path(tmp).resolve()
        t = Trial(parent, "starter")
        # entry is v0.2-only. Compare rule sets on the same v0.1-compatible source.
        require(t.core("check", "--rules", "v0.1", rc=2)["diagnostics"][0]["reason"]
                == "UNSUPPORTED_ATTRIBUTE", "legacy entry")
        common = t.original.replace("#[core_contracts::entry(use_units)]\n", "")
        t.src.write_text(common)
        current = t.core("check")
        legacy = t.core("check", "--rules", "v0.1")
        require(current["snapshot"] != legacy["snapshot"], "rule versions shared a snapshot")
        stale = t.core("query", t.symbol, "--snapshot", legacy["snapshot"], rc=2)
        require(stale["status"] == "STALE" and "result" not in stale, "stale proof returned")

        for unit in ("core-contracts", "core-spec"):
            for f in ("Cargo.toml", "src/lib.rs"):
                path = parent / "crates" / unit / f
                old = path.read_bytes()
                path.write_bytes(old + b"\n")
                doc = t.core("check", rc=2)
                reasons = {d["reason"] for d in doc["diagnostics"]}
                require(doc["status"] == "UNKNOWN" and "MACRO_CONTENT_MISMATCH" in reasons, "SDK drift")
                path.write_bytes(old)
        build = parent / "crates/core-contracts/build.rs"
        build.write_text('fn main() { panic!("must not run"); }')
        doc = t.core("check", rc=2)
        require(doc["diagnostics"][0]["reason"] == "UNTRUSTED_MACRO", "unexpected SDK target")
        build.unlink()

        for signature, expression in (("u32", "let _ = n.count_ones();"), ("usize", "for _ in 0..n {}")):
            t.src.write_text(common + "\n#[core_contracts::contract(no_alloc, no_panic)]\n"
                             + f"pub fn extra(n: {signature}) {{ {expression} }}\n")
            require(t.core("check")["status"] == "PASS", "v0.2 regression")
            require(t.core("check", "--rules", "v0.1", rc=2)["status"] == "UNKNOWN", "v0.1 drift")
        t.src.write_text(t.original + "\nfn private_sentinel() {}\n")
        raw = t.core("check")
        require("private_sentinel" in json.dumps(raw), "missing warning control")
        broker = ROOT / "skills/core-rust/scripts/agent.py"
        for args in (["check"], ["query", t.symbol], ["impact", t.symbol], ["verify", t.symbol, "--seed", "7"]):
            out = subprocess.check_output([sys.executable, "-I", "-B", broker, *args], cwd=t.work, env=t.env)
            doc = json.loads(out)
            require(doc["schema"] == "core.public.v1" and b"private_sentinel" not in out, "private data")
            require("cache" not in doc and "stats" not in doc and str(t.work).encode() not in out, "internal fields")
        print("SDK manifests, sources, targets, rule isolation and public view passed")


if __name__ == "__main__":
    check()
