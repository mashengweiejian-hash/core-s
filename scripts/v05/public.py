"""Replay the public G2 library baseline and the independent starter controls."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ARCHIVE = "pkg-config-0.3.34"
SHA = "f6b464fbc74e149a392436b17d523f769e057cb6877f6a5c4618bc6f11800548"
REV = "a8852cc148f8f7d504bf3a62444c298dcd3637f0"
ROOTS = ("find_library", "probe_library", "target_supported", "get_variable")
ATTR = b"#[core_contracts::contract(no_panic)]\n"
CONTROL = [
    ("clean", "", 0, None),
    ("panic", "panic!();", 1, ("PANIC", "EXPLICIT_PANIC")),
    ("panic-literal", 'panic!("capacity exceeded");', 2, ("UNKNOWN", "UNSUPPORTED_STATEMENT")),
    ("box", "let _heap = Box::new(amount);", 1, ("ALLOC", "EXPLICIT_HEAP_REQUEST")),
    ("vec", "let _heap = vec![amount];", 2, ("UNKNOWN", "UNSUPPORTED_EXPRESSION")),
]


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cached(name, digest):
    cache = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")) / "registry/cache"
    for p in cache.glob("*/" + name + ".crate"):
        if sha(p) == digest:
            return p
    raise FileNotFoundError(f"Missing {name}.crate with locked digest")


def unpack(archive, name, digest, dest):
    require(sha(archive) == digest, "archive mismatch")
    with tarfile.open(archive) as arc:
        require(all(e.name.startswith(name + "/") and (e.isfile() or e.isdir())
                    for e in arc), "unexpected archive member")
        arc.extractall(dest, filter="data")
    return dest / name


def prepare(base, cli):
    # Supply only the four third-party sources in the reviewed SDK closure.
    src = base / "sources"
    for p in tomllib.loads((ROOT / "examples/starter/Cargo.lock").read_text())["package"]:
        if "checksum" in p:
            name = p["name"] + "-" + p["version"]
            d = unpack(cached(name, p["checksum"]), name, p["checksum"], src)
            files = {f.relative_to(d).as_posix(): sha(f) for f in d.rglob("*") if f.is_file()}
            (d / ".cargo-checksum.json").write_text(json.dumps(dict(files=files, package=p["checksum"])))
    for sdk in ("core-contracts", "core-spec"):
        shutil.copytree(ROOT / "crates" / sdk, base / "crates" / sdk,
                        ignore=shutil.ignore_patterns("target"))
    home, owner = base / "cargo", base / "owner"
    home.mkdir()
    owner.mkdir(mode=0o700)
    (home / "config.toml").write_text('[source.crates-io]\nreplace-with = "snapshot"\n'
                                      '[source.snapshot]\ndirectory = ' + json.dumps(src.as_posix())
                                      + '\n[net]\noffline = true\n')
    env = dict(os.environ, CARGO_HOME=str(home), CARGO_NET_OFFLINE="true",
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               HOME=str(owner), USERPROFILE=str(owner), CARGO_TARGET_DIR=str(base / "target"),
               PATH=str(cli.parent) + os.pathsep + os.environ["PATH"])
    require(Path(shutil.which("cargo-core", path=env["PATH"])).samefile(cli), "CLI resolution")
    return env


def check(app, env, rc, rules="v0.4"):
    p = subprocess.run(["cargo", "core", "check", "--rules", rules, "--schema",
                        "core.agent.v3", "--json"], cwd=app, env=env, stdout=subprocess.PIPE)
    doc = json.loads(p.stdout)
    require(doc["schema"] == "core.agent.v3" and doc["command"] == "check"
            and p.returncode == rc == doc["strict_exit_code"] == doc["effective_exit_code"]
            and doc["status"] == ["PASS", "REJECT", "UNKNOWN"][rc], "verdict drift")
    errors = [(d["code"], d["reason"]) for d in doc["diagnostics"] if d["severity"] != "warning"]
    return doc, errors


def native(app, env):
    for command in ("build", "test"):
        subprocess.run(["cargo", command, "--lib", "--frozen"], cwd=app, env=env, check=True)


def pilot(base, env, archive, compare):
    app = unpack(archive or cached(ARCHIVE, SHA), ARCHIVE, SHA, base)
    require(json.loads((app / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"] == REV
            and tomllib.loads((app / "Cargo.toml").read_text())["package"]["license"]
            == "MIT OR Apache-2.0", "upstream identity")
    src = app / "src/lib.rs"
    clean = src.read_bytes()
    names = tuple(x.decode() for x in re.findall(rb"^pub fn (\w+)\(", clean, re.M))
    require(names == ROOTS, "selection drift")
    native(app, env)
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--unidiff-zero",
                    str(HERE / "pkg-config.patch")], cwd=app, check=True)
    full = src.read_bytes()
    require(full.count(ATTR) == len(ROOTS) and full.replace(ATTR, b"") == clean, "body changed")
    native(app, env)
    results = {}
    for name in ("all", *ROOTS, "restored"):
        if name in ROOTS:
            signature = b"pub fn " + name.encode() + b"("
            one, count = re.subn(rb"^" + re.escape(signature), ATTR + signature, clean, flags=re.M)
            require(count == 1 and one.replace(ATTR, b"") == clean, "ambiguous signature")
            src.write_bytes(one)
        else:
            src.write_bytes(full)
        doc, errors = check(app, env, 2)
        require(errors == [("UNKNOWN", "FILE_ATTRIBUTE"), ("UNKNOWN", "NO_ROOTS")]
                and doc["coverage"]["complete"] is False and not doc.get("roots")
                and doc.get("inventory") is None, f"review baseline change for {name}")
        results[name] = dict(status=doc["status"], reasons=errors, entered=False)
        if compare:
            current, issues = check(app, env, 2, "v0.5")
            want = {"pkg_config::" + k for k in (ROOTS if name not in ROOTS else [name])}
            n = len(want)
            expected = dict(complete=True, R=n, N=45, U=n, V=0, T=0, F=0,
                            skipped=45 - n, support=0, generated=2)
            require(all(current["coverage"][k] == v for k, v in expected.items())
                    and current["snapshot"] != doc["snapshot"]
                    and set(current["roots"]) == want
                    and all(row["evidence"] == "unknown" for row in current["roots"].values())
                    and len(issues) == n
                    and all((d["code"], d["reason"]) == ("UNKNOWN", (
                        "UNPROVEN_HEAP_DROP" if d["symbol"].split("::")[-1] in ROOTS[:2]
                        else "UNMODELED_TRAIT_IMPL")) for d in current["diagnostics"]
                        if d["severity"] != "warning")
                    and {d["symbol"] for d in current["diagnostics"]
                         if d["severity"] != "warning"} == want, f"v0.5 inventory drift for {name}")
            results[name]["v0.5"] = dict(coverage=expected, roots=sorted(want), reasons=issues)
    return dict(commit=REV, mode="reproduction", measured_roots=0, attempts=results)


def controls(base, env, compare):
    app = base / "examples/starter"
    shutil.copytree(ROOT / "examples/starter", app, ignore=shutil.ignore_patterns("target"))
    src = app / "src/lib.rs"
    clean = src.read_bytes()
    site = b"    if amount >"
    require(clean.count(site) == 1, "starter drift")
    results = {}
    extra = [
        ("empty", "let _: Vec<u8> = vec![];", 2, ("UNKNOWN", "UNSUPPORTED_EXPRESSION")),
        ("zero", "let _ = vec![amount; 0];", 2, ("UNKNOWN", "UNSUPPORTED_EXPRESSION")),
        ("zero-effect", "let _ = vec![Box::new(amount); 0];", 2, ("UNKNOWN", "UNSUPPORTED_EXPRESSION")),
    ]
    for name, stmt, rc, expected in CONTROL + (extra if compare else []):
        guard = ("    if amount == 42 { " + stmt + " }\n").encode() if stmt else b""
        src.write_bytes(clean.replace(site, guard + site))
        doc, errors = check(app, env, rc)
        require(errors == ([expected] if expected else []) and doc["coverage"]["R"] == 1,
                f"control drift for {name}")
        results[name] = dict(status=doc["status"], errors=errors)
        if compare:
            why = {"panic-literal": ("PANIC", "EXPLICIT_PANIC"),
                   "vec": ("ALLOC", "VECTOR_ALLOCATION"),
                   "empty": None, "zero": None,
                   "zero-effect": ("ALLOC", "EXPLICIT_HEAP_REQUEST")}.get(name, expected)
            new, got = check(app, env, int(why is not None), "v0.5")
            require(got == ([why] if why else []) and new["coverage"]["R"] == 1
                    and new["snapshot"] != doc["snapshot"], f"v0.5 drift for {name}")
            results[name]["v0.5"] = dict(status=new["status"], errors=got)
    return results


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cli", required=True, type=Path)
    p.add_argument("--archive", type=Path)
    p.add_argument("--only", choices=["pilot", "controls", "both"], default="both")
    p.add_argument("--compare-v05", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as work:
        base = Path(work).resolve()
        env = prepare(base, args.cli.resolve(strict=True))
        if args.only != "controls":
            print(json.dumps(pilot(base, env, args.archive, args.compare_v05), sort_keys=True))
        if args.only != "pilot":
            print(json.dumps(controls(base, env, args.compare_v05), sort_keys=True))


if __name__ == "__main__":
    main()
