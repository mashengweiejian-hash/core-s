"""Offline M0 public cohort. Requires Python 3.12+, cached SDK sources and pinned .crates."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
from v05.public import ATTR, prepare, require, sha, unpack


def dump(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def execute(args, app, env, log, codes=(0,)):
    p = subprocess.run(args, cwd=app, env=env, capture_output=True, timeout=180)
    log.with_suffix(".out").write_bytes(p.stdout)
    log.with_suffix(".err").write_bytes(p.stderr)
    log.with_suffix(".rc").write_text(str(p.returncode))
    require(p.returncode in codes, f"{log.name}: exit {p.returncode}")
    return p.stdout


def observer_links(messages):
    libraries, dependencies = [], set()
    for line in messages.splitlines():
        artifact = json.loads(line)
        if artifact["reason"] != "compiler-artifact":
            continue
        for filename in artifact["filenames"]:
            path = Path(filename)
            if artifact["target"]["name"] == "easings":
                if path.suffix == ".rlib":
                    libraries.append(path)
            else:
                # Proc macros and other dependencies may have distinct output directories.
                dependencies.add(path.parent)
    require(len(libraries) == 1 and libraries[0].is_file(), "expected one easings rlib")
    flags = []
    for directory in sorted(dependencies):
        flags.extend(["-L", f"dependency={directory}"])
    return [*flags, "--extern", f"easings={libraries[0]}"]


def native(app, env, folder, name, meta):
    build = ["cargo", "build", "--frozen", "--lib"]
    if meta["lib"] == "easings":
        build.append("--message-format=json")
    messages = execute(build, app, env, folder / (name + "-build"))
    args = ["cargo", "test", "--frozen", "--lib"]
    for target in meta["integration"]:
        args += ["--test", target]
    text = execute(args, app, env, folder / (name + "-test"))
    counts = re.findall(rb"test result: ok\. (\d+) passed; 0 failed;", text)
    require(len(counts) == len(meta["integration"]) + 1, "native test target missing")
    total = sum(map(int, counts))
    if meta["lib"] == "easings":
        # The upstream crate has no runnable unit tests. Keep this separate.
        probes = [f"for t in [0.25, 0.5, 0.75] {{ assert!({r['symbol']}(t).is_finite()); }}"
                  for r in meta["candidates"] if not r["excluded"]]
        target = Path(env["CARGO_TARGET_DIR"]) / "debug"
        source = target / "observe.rs"
        source.write_text("fn main() {\n" + "\n".join(probes) + "\n}\n")
        binary = target / ("observe.exe" if sys.platform == "win32" else "observe")
        execute(["rustc", "--edition=2021", source, *observer_links(messages), "-o", binary],
                app, env, folder / (name + "-observer-build"))
        execute([binary], app, env, folder / (name + "-observer"))
        return dict(native=total, separate_finiteness=len(probes) * 3)
    require(total > 0, "no native tests")
    return dict(native=total)


def selection(app, meta):
    selected = {}
    for row in meta["candidates"]:
        if row["excluded"]:
            continue
        symbol = row["symbol"]
        require(symbol not in selected, "duplicate function")
        source = (app / row["file"]).read_bytes()
        start = sum(map(len, source.splitlines(keepends=True)[:row["line"] - 1]))
        name = symbol.split("::")[-1].encode()
        require(re.match(rb"(?:pub(?:\(crate\))? )?(?:const )?fn " + name + rb"\b",
                         source[start:]), "anchor")
        body = re.match(rb"(?ms)[^{]*(\{.*?^\})", source[start:])
        require(body and hashlib.sha256(body[1]).hexdigest() == row["body"], "body drift")
        selected[symbol] = row
    return selected


def inputs(app):
    return {p.relative_to(app): p.read_bytes() for p in app.rglob("*") if p.is_file()}


def patch(app, before, manifest, roots):
    for path, data in before.items():
        lines = {row["line"] for row in roots.values() if row["file"] == path.as_posix()}
        if lines:
            marked = b"".join((ATTR if i in lines else b"") + b
                              for i, b in enumerate(data.splitlines(keepends=True), 1))
            require(marked.count(ATTR) == len(lines) and marked.replace(ATTR, b"") == data,
                    "non-reversible annotation")
            (app / path).write_bytes(marked)
    toml = Path("Cargo.toml")
    (app / toml).write_bytes(before[toml] + manifest.encode())


def project(base, env, folder, archive, name, meta, policy):
    app = unpack(archive, name, meta["archive"], base)
    folder.mkdir()
    require(sha(app / "Cargo.toml") == meta["manifest"]
            and json.loads((app / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"]
            == meta["revision"], "source mismatch")
    lock = app / "Cargo.lock"
    generate = ["cargo", "generate-lockfile", "--offline"]
    if not lock.exists():
        execute(generate, app, env, folder / "original-lock")
    require(sha(lock) == meta["pristine_lock"], "original lock mismatch")
    roots = selection(app, meta)
    before = inputs(app)
    tests = native(app, env, folder, "native", meta)
    require(inputs(app) == before, "native input drift")
    marked = base / ("marked-" + name)
    shutil.copytree(app, marked)
    patch(marked, before, policy["addition"], roots)
    execute(generate, marked, env, folder / "annotated-lock")
    require(sha(marked / "Cargo.lock") == meta["marked_lock"], "SDK lock mismatch")
    annotated = inputs(marked)
    require(native(marked, env, folder, "marked", meta) == tests, "native count drift")
    require(inputs(marked) == annotated, "annotated inputs changed")
    dump(folder / "ready.json", tests)
    return marked, roots, tests, annotated


def evidence(app, env, folder, roots, policy):
    raw = execute(["cargo", "core", "check", "--rules", policy["rules"], "--schema",
                   policy["schema"], "--json"], app, env, folder / "check", (0, 1, 2))
    doc = json.loads(raw)
    rc = int((folder / "check.rc").read_text())
    require(doc["schema"] == policy["schema"] and doc["command"] == "check"
            and rc == doc["strict_exit_code"] == doc["effective_exit_code"], "receipt mismatch")
    c = doc["coverage"]
    require(c.get("complete") is True and c.get("R") == len(roots)
            and set(doc["roots"]) == set(roots), "incomplete root inventory")
    require(c["R"] == c["V"] + c["F"] + c["U"] + c["T"]
            and not c["T"] and c["N"] == c["R"] + c["support"] + c["skipped"], "bad denominator")
    return dict(status=doc["status"], coverage=c, roots={k: v["evidence"]
                for k, v in doc["roots"].items()},
                diagnostics=[{k: d.get(k) for k in ("symbol", "code", "reason", "severity",
                                                     "span", "path")}
                             for d in doc["diagnostics"] if d["severity"] != "warning"])


def run(args, role):
    result = {}
    cli = getattr(args, role).resolve(strict=True)
    out = args.output / role
    out.mkdir()
    catalog = json.loads((HERE / "pilots.json").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve(strict=True)
        env = prepare(base, cli)
        ready = {}
        for name, meta in catalog["projects"].items():
            print(role, name, "native", flush=True)
            ready[name] = project(base, env, out / name, args.archives / (name + ".crate"),
                                  name, meta, catalog["policy"])
        for name, (app, roots, tests, annotated) in ready.items():
            print(role, name, "check", flush=True)
            row = evidence(app, env, out / name, roots, catalog["policy"])
            require(all(path.read_bytes() == data for rel, data in annotated.items()
                        for path in [app / rel]), "check changed an input")
            result[name] = {**row, **tests}
            print(name, row["coverage"], flush=True)
    dump(out / "rows.json", result)
    return result


def main():
    parser = argparse.ArgumentParser()
    for name in ("release", "dev", "archives", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    md = {k: sha(getattr(args, k)) for k in ("release", "dev")}
    require(md["release"] != md["dev"], "two distinct builds required")
    md["inputs"] = sha(HERE / "pilots.json")
    dump(args.output / "identity.json", md)
    original = run(args, "release")
    require(run(args, "dev") == original, "paired evidence drift")
    require(sum(v["coverage"]["R"] for v in original.values()) == 93, "root drift")
    require(all(sha(getattr(args, k)) == md[k] for k in ("release", "dev")), "binary drift")
    print("93 roots, two identical v0.5 projections")


if __name__ == "__main__":
    main()
