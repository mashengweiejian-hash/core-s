#!/usr/bin/env python3
"""Independent consumer checks for SDK identity, rule selection and the public JSON view."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from e2e import ROOT, Trial, require
from published import sdk_08


def wrapper_probe(t, parent, snapshot):
    """Compare Cargo in an isolated target. Never fall back to unwrapped checks."""
    if not sys.platform.startswith("linux"):
        return
    root = parent / "wrapper-probe"
    root.mkdir()
    old = root / snapshot
    new = root / "native" / snapshot / "env"
    new.parent.mkdir(parents=True)
    for mode, path in (("direct", None), ("legacy", old), ("snapshot", new)):
        env = dict(t.env, CARGO_TARGET_DIR=str(root / "target"))
        env.pop("RUSTC_WORKSPACE_WRAPPER", None)
        if path:
            path.symlink_to("/usr/bin/env")
            env["RUSTC_WORKSPACE_WRAPPER"] = str(path)
        p = subprocess.run(["cargo", "check", "--lib", "--message-format=json", "--frozen", "--workspace"],
                           cwd=t.work, env=env, capture_output=True, timeout=180)
        dispatch = any(msg in p.stderr for msg in (b"unknown program", b"applet not found"))
        print(f"wrapper={mode} cargo_exit={p.returncode} dispatch_error={dispatch}", flush=True)
        if mode != "legacy":
            require(p.returncode == 0, "native wrapper probe failed")


def archived_inputs(app):
    crates = app.parents[1] / "crates"
    paths = (app / "Cargo.toml", app / "Cargo.lock",
             crates / "core-contracts/Cargo.toml", crates / "core-spec/Cargo.toml")
    original = {path: path.read_bytes() for path in paths}
    for path, raw in original.items():
        prior = sdk_08(raw)
        require(prior != raw, "missing current version in " + path.name)
        path.write_bytes(prior)
    return original


@contextmanager
def archived_sdk(app):
    original = archived_inputs(app)
    try:
        yield
    finally:
        for path, raw in original.items():
            path.write_bytes(raw)


def previous_sdks():
    for version in ("0.2.0", "0.2.1", "0.3.0", "0.4.0", "0.5.0", "0.6.0", "0.7.0", "0.8.0"):
        with tempfile.TemporaryDirectory(prefix="paired-sdk-") as tmp:
            parent = Path(tmp).resolve()
            t = Trial(parent, "starter")
            for path in (t.work / "Cargo.toml", t.work / "Cargo.lock",
                         parent / "crates/core-contracts/Cargo.toml",
                         parent / "crates/core-spec/Cargo.toml"):
                raw = path.read_bytes()
                require(b'1.0.0"' in raw, "version fixture")
                path.write_bytes(raw.replace(b'1.0.0"', version.encode() + b'"'))
            t.cargo("check", "--workspace", "--frozen")
            require(t.core("check", "--rules", "v0.8")["status"] == "PASS", version)
            refused = t.core("check", "--rules", "v1.0", rc=2)
            require(refused["status"] == "UNKNOWN" and any(
                    d["reason"] == "SDK_VERSION" for d in refused["diagnostics"]), version)
            print("Prior SDK accepted only for frozen rules", version, flush=True)


def check():
    with tempfile.TemporaryDirectory(prefix="sdk-test-") as tmp:
        parent = Path(tmp).resolve()
        t = Trial(parent, "starter")
        common = t.original.replace("#[core_contracts::entry(use_units)]\n", "")
        t.src.write_text(common)
        current = t.core("check")
        wrapper_probe(t, parent, current["snapshot"])
        native = parent / "target/core/v1/native"
        require(not list(native.iterdir()), "temporary channel left behind")
        slot = native / current["snapshot"]
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", slot, parent], check=True)
        else:
            slot.symlink_to(parent, target_is_directory=True)
        blocked = t.core("check", rc=2)
        require(blocked["diagnostics"][0]["reason"] == "NATIVE_CHANNEL_DIRECTORY"
                and slot.samefile(parent) and not (parent / "env").exists() and not (parent / "core-rustc.exe").exists(), "redirected channel")
        if os.name == "nt":
            slot.rmdir()
        else:
            slot.unlink()
        legacy = t.core("check", "--rules", "v0.8")
        require(current["snapshot"] != legacy["snapshot"], "rule versions shared a snapshot")
        stale = t.core("query", t.symbol, "--snapshot", legacy["snapshot"], rc=2)
        require(stale["status"] == "STALE" and "result" not in stale, "stale proof returned")

        for unit in ("core-contracts", "core-spec"):
            for f in ("Cargo.toml", "src/lib.rs"):
                path = parent / "crates" / unit / f
                old = path.read_bytes()
                path.write_bytes(old + b"\n")
                doc = t.core("check", rc=2)
                reasons = {d["reason"] for d in doc["diagnostics"]}
                require(doc["status"] == "UNKNOWN" and "MACRO_CONTENT_MISMATCH" in reasons, "SDK drift")
                path.write_bytes(old)
        build = parent / "crates/core-contracts/build.rs"
        build.write_text('fn main() { panic!("must not run"); }')
        doc = t.core("check", rc=2)
        require(doc["diagnostics"][0]["reason"] == "UNTRUSTED_MACRO", "unexpected SDK target")
        build.unlink()

        for signature, expression in (("u32", "let _ = n.count_ones();"), ("usize", "for _ in 0..n {}")):
            t.src.write_text(common + "\n#[core_contracts::contract(no_alloc, no_panic)]\n"
                             + f"pub fn extra(n: {signature}) {{ {expression} }}\n")
            require(t.core("check")["status"] == "PASS", "default regression")
            require(t.core("check", "--rules", "v0.8")["status"] == "PASS", "v0.8 opt-in")
            require(t.core("check", "--rules", "v1.0")["status"] == "PASS", "explicit v1.0")
        # A changed snapshot must force native recompilation even with the same size and mtime.
        t.src.write_text(common)
        t.core("check")
        stamp = t.src.stat()
        t.src.write_text(common.replace("Ok(())", "Ok(42)"))
        require(t.src.stat().st_size == stamp.st_size, "size control")
        os.utime(t.src, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        wrong = t.core("check", rc=1)
        require(any(d["code"] == "E0308" for d in wrong["diagnostics"]), "stale native artifact")
        t.src.write_text(t.original + "\nfn private_sentinel() {}\n")
        raw = t.core("check")
        require("private_sentinel" in json.dumps(raw), "missing warning control")
        broker = ROOT / "skills/core-rust/scripts/agent.py"
        for args in (["check"], ["query", t.symbol], ["impact", t.symbol], ["verify", t.symbol, "--seed", "7"]):
            out = subprocess.check_output([sys.executable, "-I", "-B", broker, *args], cwd=t.work, env=t.env)
            doc = json.loads(out)
            require(doc["schema"] == "core.public.v1" and b"private_sentinel" not in out, "private data")
            if args[0] == "check":
                require(doc["snapshot"] == raw["snapshot"], "broker default rules")
            require("cache" not in doc and "stats" not in doc and str(t.work).encode() not in out, "internal fields")
        print("SDK manifests, sources, targets, rule isolation and public view passed")


if __name__ == "__main__":
    check()
    previous_sdks()
