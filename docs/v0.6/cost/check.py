"""Check G5 input comparability, without collecting formal timing samples."""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from v05.public import prepare, require, sha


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
        source = (HERE / "concrete.rs").read_bytes()
    files["src/lib.rs"] = source
    return files


def check(app, env, case, warm):
    argv = ["cargo", "core", "check", "--rules", "v0.5", "--schema", "core.agent.v2",
            "--json", "--stats", "--preview-stats"]
    p = subprocess.run(argv, cwd=app, env=env, capture_output=True, timeout=300)
    require(p.returncode == 0, f"check failed: {p.returncode}")
    doc = json.loads(p.stdout)
    root, visited = case["root"], case["visited"]
    require(doc["schema"] == "core.agent.v2" and doc["command"] == "check"
            and doc["status"] == "PASS" and doc["coverage"] == {
                "roots": 1, "checked": len(visited), "unknown": 0}, "strict verdict")
    stats = doc["cache"]
    require(stats["published"] and doc["preview_cache"] == []
            and all(stats["advice"][k] == 0 for k in ("attempts", "cargo_checks", "adapter_builds")),
            "preview work on PASS")
    if warm:
        require(stats["read"] == "same" and stats["reused"] == {root: "footprint"}
                and not stats["executed"], "no footprint hit")
    else:
        require(stats["executed"] == [root] and stats["visited"] == sorted(visited)
                and not stats["reused"], "missing reanalysis")
    return doc["snapshot"]


def compare(name, case, cli):
    files = inputs(name)
    digest = lambda b: hashlib.sha256(b).hexdigest()
    require({k: digest(v) for k, v in files.items()} == case["files"], "input drift")
    old, new = [s.encode() for s in case["edit"]]
    source = files["src/lib.rs"]
    require(source.count(old) == 1, "edit anchor")
    changed = source.replace(old, new)
    require(digest(changed) == case["edited_sha256"], "edit drift")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve(strict=True)
        env = prepare(base, cli)
        app = base / "examples" / name
        for f, content in files.items():
            path = app / f
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        before = check(app, env, case, False)
        require(check(app, env, case, True) == before, "unstable snapshot")
        src = app / "src/lib.rs"
        src.write_bytes(changed)
        require(check(app, env, case, False) != before, "missed edit")
        src.write_bytes(source)
        require(check(app, env, case, False) == before, "restore drift")
        require(all(sha(app / f) == h for f, h in case["files"].items()), "input changed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--dev", type=Path, required=True)
    args = parser.parse_args()
    frozen = json.loads((HERE / "frozen.json").read_bytes())
    require(set(frozen["cases"]) == {"starter", "concrete"}, "suite changed")
    require(all(sha(ROOT / f) == h for f, h in frozen["sdk"].items()), "SDK drift")
    require(not args.release.samefile(args.dev) and sha(args.release) != sha(args.dev), "same CLI")
    for role, cli in vars(args).items():
        for name, case in frozen["cases"].items():
            compare(name, case, cli.resolve(strict=True))
            print(json.dumps(dict(role=role, cli_sha256=sha(cli), rules="v0.5", case=name,
                                  checks=["initial", "warm", "edit", "restore"], status="PASS",
                                  formal_pairs=0)), flush=True)


if __name__ == "__main__":
    main()
