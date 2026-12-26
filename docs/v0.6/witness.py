"""Independent reachability control. No baseline score or SDK changes."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from baseline import HERE, require, selection, sha, unpack

LIB = "ricemath-combinatorics-0.1.0"
HARNESS = b"""
#[cfg(test)]
mod m0_direct {
    use super::rotated;

    #[test]
    #[should_panic(expected = "attempt to subtract with overflow")]
    fn unconstrained() {
        let _ = rotated(2, 0, 1);
    }

    #[test]
    fn caller_domain_examples() {
        for n in 1..=32 {
            for i in 0..n {
                for j in 0..n {
                    assert_eq!(rotated(i, j, n), (i + j) % n);
                }
            }
        }
    }
}
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    meta = json.loads((HERE / "pilots.json").read_bytes())["projects"][LIB]
    with tempfile.TemporaryDirectory() as work:
        app = unpack(args.archives / (LIB + ".crate"), LIB, meta["archive"], Path(work).resolve())
        require(sha(app / "Cargo.lock") == meta["pristine_lock"], "lock mismatch")
        roots = selection(app, meta)
        path = app / "src/necklace.rs"
        before = path.read_bytes()
        path.write_bytes(before + HARNESS)
        require(selection(app, meta) == roots, "original body changed")
        subprocess.run(["cargo", "test", "--lib", "--frozen", "m0_direct::",
                        "--target-dir", str(app.parent / "target")], cwd=app, check=True)
        require(path.read_bytes() == before + HARNESS, "test source drift")


if __name__ == "__main__":
    main()
