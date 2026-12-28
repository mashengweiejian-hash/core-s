"""Immutable input recipe. No CLI, candidate output or environment access."""
from pathlib import Path
import hashlib
import json
from check_bare import ARM, X86
from check_guards import provider, proposal

HERE = Path(__file__).resolve().parent
ORIGIN = "9554639b17501a9f5940cef7a1770a0823e790c3"
PINS = {"ring_buffer.rs": "51ff045b4964c96195da9d07e229d78f7cf501deb5cd594e59aa2daef27a462e",
        "queue.rs": "9fe204eab0d9654cca1b4ff7fe41e4b77043940120b9e6a89afff6d6d4ef27b4",
        "LICENSE-MIT": "72c6b8dc26556fdc92e667f694699bcbec45b5e97444c82b49cafa3f18481b1a"}
TARGETS = {ARM: "arm", X86: "x86"}
NAME = "console_queue"
PREFIX = NAME+"::"
GUARD = "    if q.head >= 8 {\n        return 0;\n    }\n"
CONFIG = "stable/dev/overflow-on/panic-abort/le64/core+alloc/L1"
BASE = (HERE / "console.rs").read_text(encoding="utf8")
assert BASE.count(GUARD) == BASE.count("    peek(q)") == 1
SOURCES = dict(saved=BASE, removed=BASE.replace(GUARD, ""),
               locked=BASE.replace("    peek(q)", "    let Some(guard) = spin::try_lock(lock, owner) else {return 0;};\n    peek(q)"),
               opaque=BASE.replace("    peek(q)", '    unsafe { core::arch::asm!("nop") }\n    peek(q)'),
               denied=BASE)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def adapters():
    return {key: provider(key, "automatic") for key in ("spin", "irq")}


def manifest():
    body = """[package]
name="console_queue"
version="0.7.0"
edition="2021"
publish=false
[workspace]
exclude=["spin","irq"]
[dependencies]
spin={path="spin"}
irq={path="irq"}
core-contracts={path="../../crates/core-contracts",version="=0.7.0"}
[profile.dev]
overflow-checks=true
panic="abort"
"""
    for target, tag in TARGETS.items():
        for key, roots in [("spin", ["front","dequeue"]), ("irq", ["irq_enqueue"])]:
            row = proposal(key, target, roots, "automatic")
            row.update(id=key+"-"+tag, per_target=True, binding=PREFIX+key,
                       roots=[PREFIX+x for x in roots], returns=[])
            body += "\n[[workspace.metadata.core.trusted_boundary]]\n"
            body += "".join(f"{k}={json.dumps(v)}\n" for k,v in row.items())
    return body


def input_digest(case):
    return sha(encode([ORIGIN, PINS, manifest(), adapters(), SOURCES[case], case != "denied"]))


def matrix(rows):
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, indent=2).encode()+b"\n"
    cols = list("id rules target input_sha256 config grade boundary diagnostic exit uncovered".split())
    md = ["# Core S v0.8 · OS library capability matrix", "",
          "| " + " | ".join(cols) + " |", "|" + "---|"*len(cols)]
    md += ["| " + " | ".join(str(row[k]) for k in cols) + " |" for row in rows]
    return raw, ("\n".join(md)+"\n").encode()
