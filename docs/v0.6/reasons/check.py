"""M0 public, synthetic first-reason controls. Excluded from the real cohort."""
import argparse
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from v05.public import check, prepare, require, sha

REASONS = (
    "UNSUPPORTED_SIGNATURE", "TEXT_ITERATOR", "UNMODELED_OPERATOR", "BLOCK_ITEM",
    "SIGNED_LITERAL", "UNRESOLVED_VALUE", "UNPROVEN_HEAP_DROP", "UNMODELED_REEXPORT",
    "UNSUPPORTED_EXPRESSION", "RECORD_TYPE", "UNMODELED_TYPE_ALIAS", "ITERATOR",
    "UNMODELED_TRAIT_IMPL", "UNRESOLVED_CALL",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", required=True, type=Path)
    cli = parser.parse_args().cli.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve(strict=True)
        env = prepare(base, cli)
        app = base / "examples" / "reasons"
        (app / "src").mkdir(parents=True)
        for file in ("Cargo.toml", "Cargo.lock"):
            data = (ROOT / "examples/starter" / file).read_bytes().split(b"[[test]]")[0]
            (app / file).write_bytes(data.replace(b'name = "meter"', b'name = "reasons"'))
        src = app / "src/lib.rs"
        src.write_bytes((HERE / "reasons.rs").read_bytes())
        doc, errors = check(app, env, 2, "v0.5")
        expected = {"reasons::" + name.lower(): name for name in REASONS}
        actual = {}
        for row in doc["diagnostics"]:
            if row["severity"] != "warning":
                actual.setdefault(row["symbol"], row["reason"])
        print(json.dumps(dict(cli_sha256=sha(cli), fixture_sha256=sha(src), rules="v0.5",
                              matches=sum(actual.get(k) == v for k, v in expected.items()),
                              expected=len(expected), first=actual, coverage=doc["coverage"]),
                         sort_keys=True))
        require(doc["coverage"]["complete"] and doc["coverage"]["R"] == doc["coverage"]["U"]
                == len(REASONS) and set(doc["roots"]) == set(expected)
                and all(r["evidence"] == "unknown" for r in doc["roots"].values())
                and all(c == "UNKNOWN" for c, _ in errors) and actual == expected, "reason drift")


if __name__ == "__main__":
    main()
