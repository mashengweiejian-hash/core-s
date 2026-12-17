"""Exact operation oracles and four-family legacy limits."""
from change import validate
from run import ROOT, LEGACY, load, suite

binary = ROOT / "bin/cargo-core"
suites = {"development": 64, "new-families": 16}
if not LEGACY:
    suites.update({"ops-dev": 24, "ops-new": 12})
for name, size in suites.items():
    cases = ROOT / "tests" / (name + ".json")
    assert len(load(cases)) == size
    suite(ROOT, binary, cases, ROOT / "out" / name, name.startswith("ops-"))
if not LEGACY:
    validate(binary, ROOT, ROOT / "out/changes")
