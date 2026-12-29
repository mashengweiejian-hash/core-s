"""Current SDK and locked examples, with the archived concrete input as data only."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COST = ROOT / "docs/v0.6/cost"


def inputs(name):
    starter = ROOT / "examples/starter"
    files = {f: (starter / f).read_bytes() for f in ("Cargo.toml", "Cargo.lock")}
    if name == "starter":
        files["tests/core_verify.rs"] = (starter / "tests/core_verify.rs").read_bytes()
        source = (starter / "src/lib.rs").read_bytes()
    else:
        files["Cargo.toml"] = files["Cargo.toml"].split(b"[[test]]")[0]
        for key in files:
            files[key] = files[key].replace(b'name = "meter"', b'name = "meter_u8"')
        source = (COST / "concrete.rs").read_bytes()
    files["src/lib.rs"] = source
    return files
