#!/usr/bin/env python3
"""Explicit v0.6 Unix history. No old-version runs, installation or RC dispatch."""
import argparse
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import regress

RULE = "v0.6"


def adapt(work):
    """Only test expectations in the disposable copy. Keep all source and inputs."""
    tests = work / "tests"

    def change(script, before, after):
        path = tests / (script + ".py")
        data = path.read_text()
        assert data.count(before) == 1, before
        text = data.replace(before, after)
        compile(text, str(path), "exec")
        path.write_text(text)

    # Validate the explicit rule independently before applying the frozen
    # shape. Argument parsing failure precedes any rule selection.
    change('replay', '    if not LEGACY and isinstance(value,dict)',
           '''    if shape is SCHEMA:
        value = value.copy()
        if any(d["reason"] == "BAD_ARGUMENT" for d in value["diagnostics"]):
            assert "rules" not in value
        else:
            assert value.pop("rules") == "v0.6"
    if not LEGACY and isinstance(value,dict)''')
    change('boundaries', 'trial("public reexport", 2, "REEXPORT",',
           'trial("public reexport", 0,')
    change('boundaries', 'trial("unmodeled macro", 2, "UNSUPPORTED_EXPRESSION"',
           'trial("unmodeled macro", 1, "VECTOR_ALLOCATION"')
    change('prove', '("unknown-std.rs","loop.rs")',
           '("unknown-std.rs","loop.rs","error-conversion.rs")')

    # The versioned type identity includes local and imported names. Binding
    # changes invalidate every type stamp. Body changes retain the old checks.
    change('cache', 'c=r.pair("private-rename",mode="changed",run=[READ],hits=STABLE)',
           'c=r.pair("private-rename",mode="changed",run=ALL,hits={})')
    change('cache', 'c["visited"]==sorted([READ,BACK+"decode"])',
           'c["visited"]==sorted([*ALL,BACK+"decode"])')
    change('cache', 'run=[S,BACK+"take"],hits={TOP:"interface",OTHER:"footprint"}',
           'run=[S,BACK+"take",TOP,OTHER],hits={}')
    change('run', '   if LEGACY: row = dict(row,expected=\'UNKNOWN\')',
           '''   if not ops and row["case"] in {"outside_fields1","outside_loops3"}:
    assert row["expected"] == "UNKNOWN"
    row = dict(row,expected="PASS")''')


def collect(binary, out):
    if not __debug__ or sys.platform not in ("darwin", "linux"):
        raise RuntimeError("Unix with assertions enabled required")
    out.mkdir(parents=True)
    args = SimpleNamespace(binary=binary, save=out/RULE, rules=RULE, part="all")
    original = regress.unpack

    def versioned(path):
        keys = original(path)
        adapt(path)
        return keys

    regress.unpack = versioned
    try:
        with tempfile.TemporaryDirectory(prefix="history06-") as tmp:
            work = Path(tmp).resolve()
            try:
                regress.run(work, args)
            except BaseException:
                if (work / "out").is_dir():
                    shutil.copytree(work / "out", out / "failed")
                raise
    finally:
        regress.unpack = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--save", type=Path, required=True)
    options = parser.parse_args()
    binary = options.binary.resolve(strict=True)
    folder = options.save.resolve()
    if not __debug__:
        parser.error("assertions disabled")
    collect(binary, folder)
