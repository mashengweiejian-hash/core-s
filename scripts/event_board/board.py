"""Immutable input recipe and rendering only. No dependency on a checker."""
from hashlib import sha256
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "examples/event-board"
DOC = ROOT / "docs/v1.0"
SOURCE = "logic/src/lib.rs"
PREFIX = "logic::"
SDK = {"core-contracts": "58f401da55a503fb3f0337b5368c40d8cd837050",
       "core-spec": "1112f7f6b8420912ca460e84508743a2dede00ca"}
TARGETS = {"aarch64-unknown-none": "arm", "aarch64-unknown-none-softfloat": "soft",
           "x86_64-unknown-none": "x86"}
ROOTS = ("Field::encode", "Field::decode", "schedule", "peek", "front", "dispatch")
FILES = ("Cargo.lock", "Cargo.toml", "rust-toolchain.toml", "boot/Cargo.toml",
         "boot/src/main.rs", "other/Cargo.toml", "other/src/lib.rs", "logic/Cargo.toml",
         SOURCE, "spin/Cargo.toml", "spin/src/lib.rs")
BASE = (APP / SOURCE).read_bytes().decode()
CALL = "    peek(q, slot)"


def edit(old, new=""):
    assert BASE.count(old) == 1
    return BASE.replace(old, new)


SOURCES = dict(saved=BASE,
               endian=edit("from_le_bytes([1u8", "from_be_bytes([1u8"),
               copy=edit("out.copy_from_slice", "out[..1].copy_from_slice"),
               bounds=edit("    if slot >= 4 {\n        return 0;\n    }\n"),
               opaque=edit(CALL, '    unsafe { core::arch::asm!("nop") }\n'+CALL),
               locked=edit(CALL, "    let Some(guard) = spin::try_lock(lock, owner) else {return 0;};\n"+CALL),
               lost=edit(next(line for line in BASE.splitlines(True) if "cfg_attr" in line)),
               off=BASE, denied=BASE)
COLS = "id rules target package library feature input tool grade boundary diagnostic exit coverage omitted".split()


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return sha256(data).hexdigest()


def digest(app, source, feature, permission):
    files = {p: sha(source.encode() if p == SOURCE else (app/p).read_bytes()) for p in FILES}
    return sha(encode([files, feature, permission, SDK, "stable/dev/abort/le64/overflow-on/L1"]))


def matrix(rows):
    assert all(set(r) == set(COLS) for r in rows)
    raw = json.dumps(rows, sort_keys=True, indent=2).encode()+b"\n"
    md = ["# Core S v1.0 · Event board", "", "| "+" | ".join(COLS)+" |", "|"+len(COLS)*"---|"]
    md += ["| "+" | ".join(str(r[k]) for k in COLS)+" |" for r in rows]
    return raw, ("\n".join(md)+"\n").encode()
