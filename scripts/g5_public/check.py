"""G5 public projects. Run the three LSP tasks alone with --light."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback

from cohort import PKG, PINS, replay, require, review, save, sha
import experience


def archives(base, catalog, light):
    expected = {name: meta["archive"] for name, meta in catalog["projects"].items()}
    expected[PKG] = replay.pkg.SHA
    if light:
        expected = {experience.LIB: expected[experience.LIB]}
    files = {}
    for name, digest in expected.items():
        filename = name + ".crate"
        if source := os.getenv("CORE_G5_ARCHIVES"):
            path = Path(source).resolve(strict=True) / filename
        elif not light and os.getenv("GITHUB_ACTIONS") == "true":
            path = base / filename
            url = f"https://static.crates.io/crates/{name.rsplit('-', 1)[0]}/{filename}"
            subprocess.run(["curl.exe" if os.name == "nt" else "curl", "--disable", "--fail",
                            "--location", "--silent", "--show-error", "--proto", "=https",
                            "--retry", "3", "--max-time", "60", "--output", path, url],
                           timeout=250, check=True)
        else:
            path = replay.pkg.cached(name, digest)
        require(path.is_file() and not path.is_symlink() and sha(path) == digest, name + ": archive mismatch")
        files[name] = path
    return files


def check_public(doc):
    # Only whitelisted fields from pinned upstream sources enter these JSONs.
    # In particular, archive paths, URIs, command lines and process output stay out.
    if isinstance(doc, dict):
        for key, value in doc.items():
            check_public(key)
            check_public(value)
    elif isinstance(doc, list):
        for entry in doc:
            check_public(entry)
    elif isinstance(doc, str):
        require(not re.search(r"(?i)file:|[a-z]:[\\/]|^[/\\]|(?:^|[\\/])\.\.[\\/]|"
                              r"/(?:Users|private|tmp|home|var|runner|opt)/|https?://", doc),
                "disallowed path or address in public projection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--light", action="store_true")
    args = parser.parse_args()
    dest = Path(os.environ["CORE_G5_OUT"]).resolve(strict=True) if os.getenv("CORE_G5_OUT") else None
    if dest:
        require(dest.is_dir(), "output must be an existing directory")
    cli = Path(shutil.which("cargo-core")).resolve(strict=True)
    identity = sha(cli)
    for name, digest in PINS.items():
        require(sha(replay.DOC / name) == digest, "cohort input mismatch")
    catalog = json.loads((replay.DOC / "pilots.json").read_bytes())
    with tempfile.TemporaryDirectory(prefix="g5-") as tmp:
        base = Path(tmp).resolve(strict=True)
        files = archives(base, catalog, args.light)
        # Exercise first, so an editor regression is visible without two full cold builds.
        tasks = dict(experience.run(cli, catalog, files[experience.LIB]), platform=sys.platform, binary=identity)
        check_public(tasks)
        print(f"LSP {tasks['tasks']} public tasks, {tasks['saves']} saves", flush=True)
        if dest:
            save(dest / "public-experience.json", tasks)
        if not args.light:
            from published import published
            old, prior = review(published(base), catalog, files, base / "published", archived=True)
            result, projection = review(cli, catalog, files, base / "cohort")
            require(prior == projection and old["score"] == result["score"], "published parity")
            print("G3-RECORD", json.dumps(dict(case="public97", common=result["common96_sha256"],
                  directories=2, rules=replay.RULE, score=result["score"], digest=result["projection_sha256"])), flush=True)
            check_public(result)
            check_public(json.loads(projection))
            print(json.dumps(result, sort_keys=True), flush=True)
            if dest:
                with (dest / "public-projection.json").open("xb") as out:
                    out.write(projection)
                save(dest / "public-result.json", result)
        require(sha(cli) == identity, "candidate changed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Preserve the stage and line of first failure without dumping raw child I/O.
        detail = str(exc) if isinstance(exc, (ValueError, AssertionError)) else ""
        if not re.fullmatch(r"[A-Za-z0-9_.,'(): =+\[\]-]{1,200}", detail):
            detail = ""
        where = " > ".join(f"{Path(frame.filename).name}:{frame.lineno}"
                           for frame in traceback.extract_tb(exc.__traceback__))
        print(type(exc).__name__, where, detail, file=sys.stderr, flush=True)
        raise SystemExit(1) from None
