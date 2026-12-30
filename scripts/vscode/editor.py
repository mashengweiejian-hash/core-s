"""G4 real local VS Code host. Only public fixtures and temporary profiles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import sqlite3
import subprocess as sp
import sys
import time
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

import package
import shutdown
from processes import Tracker

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from e2e import stage

HOST = sys.platform
WINDOWS = HOST == "win32"
MAC = HOST == "darwin"
SUFFIX = ".exe" if WINDOWS else ""
EXT = "core-s.core-s"
CANDIDATE = "core-s-1.0.0.vsix"
FIX = HERE.parents[1] / "crates/core-engine/tests"


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def sha(file):
    h = hashlib.sha256()
    with file.open("rb") as f:
        for data in iter(lambda: f.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def run(command, *, env=None, timeout=120):
    p = sp.run(command, env=env, timeout=timeout, capture_output=True)
    require(p.returncode == 0, "PROCESS_" + Path(command[0]).stem + "_" + str(p.returncode))
    return p.stdout.decode("utf-8", "replace").strip()


def editor(base):
    key = {"win32": "win32-x64-archive", "linux": "linux-x64", "darwin": "darwin-arm64"}[HOST]
    require(platform.machine().lower() in (["arm64"] if MAC else ["amd64", "x86_64"]), "ARCH")
    pin = json.loads((HERE / "editor.json").read_bytes())[key]
    archive = base / pin["url"].rsplit("/", 1)[1]
    print("G4 obtaining pinned desktop", key, pin["name"], flush=True)
    if MAC and os.environ.get("CORE_G4_DARWIN_ARCHIVE"):
        archive = Path(os.environ["CORE_G4_DARWIN_ARCHIVE"]).resolve(strict=True)
    else:
        run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "2",
             "--max-time", "140", "-o", archive, pin["url"]], timeout=310)
    require(sha(archive) == pin["sha256hash"], "EDITOR_DIGEST")
    if MAC:
        run(["ditto", "-x", "-k", archive, base])
        contents = base / "Visual Studio Code.app/Contents"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        name = info["CFBundleExecutable"]
        require(info["CFBundleIdentifier"] == "com.microsoft.VSCode"
                and info["CFBundleShortVersionString"] == pin["name"]
                and name and Path(name).name == name and name not in (".", ".."), "BUNDLE_ID")
        binary, resources = contents / "MacOS" / name, contents / "Resources/app"
        require(binary.resolve(strict=True) == binary and os.access(binary, os.X_OK), "BUNDLE_ENTRY")
    elif WINDOWS:
        with ZipFile(archive) as z:
            z.extractall(base)
        # Archives may put resources underneath a versioned directory.
        apps = [file.parent for file in base.glob("**/resources/app/product.json")
                if json.loads(file.read_bytes()).get("commit") == pin["version"]]
        bins = list(base.glob("**/Code.exe"))
        require(len(apps) == len(bins) == 1, "ARCHIVE_LAYOUT")
        binary, resources = bins[0], apps[0]
    else:
        run(["tar", "-xzf", archive, "-C", base])
        binary, resources = base / "VSCode-linux-x64/code", base / "VSCode-linux-x64/resources/app"
    require(binary.is_file() and json.loads((resources / "product.json").read_bytes())["commit"]
            == pin["version"], "EDITOR_BUILD")
    return binary, resources / "out/cli.js", pin


def driver(base):
    # Test-only extension, installed locally just like the product.
    pkg = dict(name="g4-driver", publisher="core-s-tests", displayName="G4 isolated test",
               version="0.0.1", description="Exercise a public fixture", categories=["Other"],
               main="./driver.js", engines={"vscode": "^1.85.0"}, extensionKind=["ui"],
               activationEvents=["onStartupFinished"],
               capabilities={"untrustedWorkspaces": {"supported": True}})
    file = base / "driver.vsix"
    with ZipFile(file, "x") as z:
        z.writestr(package.MANIFEST, package.manifest(pkg))
        z.writestr(package.TYPES, package.types())
        z.writestr("extension/package.json", json.dumps(pkg))
        z.writestr("extension/README.md", pkg["description"])
        z.write(package.SOURCE / "LICENSE", "extension/LICENSE")
        z.write(HERE / "driver.js", "extension/driver.js")
    return file


def controls(base):
    native = (FIX / "contracts/native.rs").read_text(encoding="utf8")
    samples = {}
    control = []
    for key, case in (("good", "enqueue"), ("bad", "unguarded"), ("dynamic", "dynamic-helper")):
        text = (FIX / "fixtures/capacity" / case / "input.rs").read_text(encoding="utf8")
        samples[key] = text
        if key != "dynamic":
            witness = native.split('"capacity/' + case + '" => {', 1)[1].split('r#"', 1)[1].split('"#', 1)[0]
            body = "\n".join(line for line in text.splitlines() if not line.startswith("#[core_contracts"))
            control.append("mod " + key + " {\n" + body + "\npub fn test() {" + witness + "}\n}")
    samples["both"] = (samples["dynamic"] + "\n#[core_contracts::contract(no_alloc)]\n"
                       "fn independent(v: &mut Vec<u8>) { v.push(9); }\n")
    path = base / "capacity.rs"
    path.write_text("\n".join(control) + "\nfn main() { good::test(); bad::test(); }", encoding="utf8")
    exe = base / ("capacity" + SUFFIX)
    run(["rustc", "--edition=2021", path, "-o", exe])
    run([exe])
    return samples


def user_grant(shared, root):
    # Pre-authorize ONLY the public test root in the stopped disposable host.
    # Do not disable Workspace Trust or touch a personal trust store.
    db = shared / "sharedStorage/state.vscdb"
    require(db.is_file() and db.resolve() == db and db.stat().st_nlink == 1, "NO_ISOLATED_STORE")
    key = "content.trust.model.key"
    uri = dict(scheme="file", authority="", path=unquote(urlsplit(root.as_uri()).path),
               query="", fragment="")
    grant = {"uriTrustInfo": [{"uri": uri, "trusted": True}]}
    conn = sqlite3.connect(db)
    try:
        with conn:
            prior = conn.execute("SELECT value FROM ItemTable WHERE key=?", (key,)).fetchone()
            require(not prior or not json.loads(prior[0]).get("uriTrustInfo"), "NOT_EMPTY")
            conn.execute("INSERT OR REPLACE INTO ItemTable (key,value) VALUES (?,?)",
                         (key, json.dumps(grant)))
            require(conn.execute("SELECT typeof(value),value FROM ItemTable WHERE key=?", (key,)).fetchone()
                    == ("text", json.dumps(grant)), "TRUST_SERIALIZATION")
    finally:
        conn.close()


def tree(public, root, writable, edited=()):
    # The only authorized editor writes are recorded changes to lib.rs and
    # build/cache output in the test target. Include empty directories.
    result = {}
    for p in public.rglob("*"):
        if writable and ((root / "target") in (p, *p.parents) or p in edited):
            continue
        require(not p.is_symlink(), "UNEXPECTED_LINK")
        result[p.relative_to(public)] = (p.stat().st_mtime_ns, sha(p)) if p.is_file() else None
    return result


def exercise(base, bundle, scenario=None):
    product = bundle / CANDIDATE
    digest = sha(product)
    require((bundle / "SHA256SUMS").read_text().strip().split() == [digest, CANDIDATE], "VSIX_DIGEST")
    package.verify(product.read_bytes(), package.metadata(), reproduce=False)
    cli = Path(shutil.which("cargo-core")).resolve(strict=True)
    version = run([cli, "core", "--version"])
    require(version.startswith("cargo-core 1.0.0 (rules v1.0 default,"), "CLI_ID")
    report = dict(host=HOST, cli=version, cli_sha256=sha(cli), vsix=digest, phases=[], exits=[])
    binary, js, pin = editor(base)
    report.update(editor=pin["name"], commit=pin["version"], editor_sha256=pin["sha256hash"])
    data, ext, shared, home, ctl, fake = [base / name for name in
                                         ("profile", "extensions", "shared", "home", "control", "probe")]
    for path in (data, ext, shared, home, ctl, fake):
        path.mkdir(mode=0o700)
    user = data / "User"
    user.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("VSCODE_", "ELECTRON_", "GITHUB_", "ACTIONS_"))
           and k.upper() not in ("CARGO_TARGET_DIR", "NODE_OPTIONS", "NODE_PATH")}
    env.update(HOME=str(home), USERPROFILE=str(home), CFFIXED_USER_HOME=str(home),
               XDG_CONFIG_HOME=str(home / "config"), XDG_CACHE_HOME=str(home / "cache"),
               XDG_DATA_HOME=str(home / "data"), CORE_G4=str(ctl),
               CARGO_HOME=os.environ.get("CARGO_HOME", str(Path.home() / ".cargo")),
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               CARGO_NET_OFFLINE="true", RUSTUP_TOOLCHAIN="stable",
               CARGO=run(["rustup", "which", "--toolchain", "stable", "cargo"]))
    if scenario:
        for k in list(env):
            if k.startswith(('RUST', 'CARGO_')):
                del env[k]
        env.update(scenario.env, CFFIXED_USER_HOME=str(scenario.lab.home))
    else:
        env.pop("RUSTC", None)
    # v0.8 does not accept a compiler override, including for host checks.
    compiler = Path(run(["rustup", "which", "--toolchain", "stable", "rustc"])).resolve(strict=True)
    cargo = Path(env["CARGO"]).resolve(strict=True)
    require(compiler.parent == cargo.parent and not compiler.is_relative_to(scenario.repo if scenario else base),
            "STABLE_TOOLCHAIN")
    if WINDOWS and scenario:
        # Windows binds the exact PATH-selected rustc.exe (including a
        # rustup proxy) in driver_identity. Keep the cold-check path intact.
        require(not env.get("RUSTC") and env["PATH"] == scenario.env["PATH"] and
                env["RUSTUP_TOOLCHAIN"] == "stable", "WINDOWS_COLD_PATH")
        driver_path = next((Path(entry) / "rustc.exe" for entry in env["PATH"].split(os.pathsep)
                            if Path(entry).is_absolute() and (Path(entry) / "rustc.exe").is_file()), None)
        require(driver_path is not None and not driver_path.resolve(strict=True).is_relative_to(scenario.repo),
                "WINDOWS_DRIVER")
        for probe in (["-vV"], ["--print", "sysroot"]):
            require(run([driver_path, *probe], env=env) == run([compiler, *probe], env=env),
                    "WINDOWS_STABLE_IDENTITY")
    else:
        env["PATH"] = str(compiler.parent) + os.pathsep + env["PATH"]
        require(not env.get("RUSTC") and Path(shutil.which("rustc", path=env["PATH"])).samefile(compiler),
                "STABLE_DISCOVERY")
    if WINDOWS:
        env.update(APPDATA=str(home / "AppData/Roaming"), LOCALAPPDATA=str(home / "AppData/Local"))
    flags = ["--user-data-dir", str(data), "--extensions-dir", str(ext), "--shared-data-dir", str(shared),
             "--disable-telemetry", "--disable-updates"]

    def code(*args):
        return run([binary, js, *flags, *args], env=dict(env, ELECTRON_RUN_AS_NODE="1"))

    print("G4 isolated install", digest, flush=True)
    code("--install-extension", product, "--force")
    code("--install-extension", driver(base), "--force")
    require(EXT + "@1.0.0" in code("--list-extensions", "--show-versions").splitlines(), "INSTALL")
    installed = ext / (EXT + "-1.0.0")
    for name in ("extension.js", "client.js"):
        require(sha(installed / name) == sha(package.SOURCE / name), "INSTALL_BYTES")
    mixed = getattr(scenario, "mixed", False)
    if mixed:
        fixtures = scenario.fixtures()
        TARGETS = fixtures["targets"]
    elif scenario:
        from g4.source import BASE, GUARD, TARGETS, SOURCES, sha as hash_bytes
        expected = {t: {k: dict(status=d["status"], snapshot=d["snapshot"], input=hash_bytes(SOURCES[k].encode()))
                        for (tr,k),d in scenario.docs.items() if tr==t and k in ("saved","removed")} for t in TARGETS}
        fixtures = dict(good=BASE, bad=SOURCES["removed"], guard=GUARD, targets=list(TARGETS), expected=expected)
    else:
        fixtures = controls(base)
        report["capacity"] = {"guarded_calls": 18, "unguarded_growth": 1}
    canary = fake / cli.name
    run(["rustc", "--edition=2021", HERE / "incompatible.rs", "-o", canary])
    marker = ctl / "launched"
    if scenario:
        public, root = scenario.repo, scenario.app
        shutil.move(root / "target", base / "prior-build")
        sdk = scenario.sdk.read_bytes()
    else:
        public = base / "public"
        root = stage(public, "starter").resolve()
    src = scenario.src if mixed else root / "src/lib.rs"
    edited = [src]
    if mixed:
        edited.append(root / "other/src/lib.rs")
        other = edited[-1].read_bytes()
    src.write_bytes((fixtures["good"] + "\n").encode())
    settings = {
        "security.workspace.trust.enabled": True, "security.workspace.trust.startupPrompt": "never",
        "telemetry.telemetryLevel": "off", "chat.disableAIFeatures": True,
        "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False,
        "update.mode": "none", "window.restoreWindows": "none", "workbench.startupEditor": "none",
        "window.confirmBeforeClose": "never", "git.enabled": False, "files.eol": "\n", "files.autoSave": "off", "files.trimFinalNewlines": False,
    }
    common = [binary, *flags, "--skip-welcome", "--skip-release-notes", "--disable-gpu",
              "--disable-crash-reporter", "--password-store=basic", "--use-inmemory-secretstorage"]
    if MAC:
        common.remove("--disable-gpu")
        common.append("--force-disable-user-env")
        common.extend(["--log", "trace"])
    # Only the hosted, disposable xvfb runner. Do not change host settings
    # or pass test flags to a user installation.
    if HOST == "linux" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
        common.append("--no-sandbox")
    phases = ["restricted", "edit", "incompatible", "disabled", "removed"]
    if scenario:
        settings.update({"coreS.bareTarget": next(iter(TARGETS)), "coreS.displayBoundaries": True})
        if mixed:
            settings.update({"coreS.libraryPackage": "logic", "coreS.features": "proof"})
        else:
            settings["coreS.rules"] = "v0.8"
        phases.insert(2, "mismatch")
    for phase in phases:
        print("G4 phase", phase, flush=True)
        writable = phase == "edit"
        if writable:
            require(not marker.exists() and not (root / "target").exists(), "UNTRUSTED_LAUNCH")
            user_grant(shared, root)
        if phase == "removed":
            code("--uninstall-extension", EXT)
            require(EXT not in code("--list-extensions").splitlines(), "UNINSTALL")
        if phase == "mismatch":
            scenario.sdk.write_bytes(sdk + b"\n// changed SDK\n")
        settings["coreS.executable"] = str(cli if writable or phase == "mismatch" else canary)
        (user / "settings.json").write_text(json.dumps(settings), encoding="utf8")
        (ctl / "input.json").write_text(json.dumps(dict(fixtures, phase=phase, root=str(root))), encoding="utf8")
        before = tree(public, root, writable, edited)
        extra = ["--disable-extension", EXT] if phase == "disabled" else []
        with (ctl / (phase + ".log")).open("xb") as log:
            started = time.time_ns()
            proc = sp.Popen([*common, *extra, root], cwd=base, env=env, stdout=log, stderr=log,
                            start_new_session=not WINDOWS)
            with Tracker(proc.pid) as tracker:
                rc = shutdown.wait(proc, tracker, binary, ctl, phase, data, bundle,
                                   345 if writable else 95, started)
        pids = []
        for key in ([phase, "reload"] if writable else [phase]):
            path = ctl / (key + ".json")
            if not path.exists():
                text = (ctl / (phase + ".log")).read_text(errors="replace").lower()
                known = ["sandbox", "display", "shared-data-dir", "user-data-dir",
                         "unknown option", "gpu process", "extension host", "fatal", "uncaught"]
                print("G4 editor exit", rc, [s for s in known if s in text])
                raise RuntimeError("NO_RECEIPT_" + key)
            receipt = json.loads(path.read_bytes())
            if not receipt["ok"]:
                print("G4 event trail", [(e["step"], e["status"]) for e in receipt["events"]])
                print("G4 control", receipt.get("observed"))
            if scenario and not receipt["ok"]:
                observed=receipt.get("observed") or {}
                print("G4 failed state", key, observed.get("status"), observed.get("version"),
                      observed.get("dirty"), observed.get("codes"), flush=True)
            if scenario and not receipt["ok"]:
                # Record counts only, independent of the driver's verdict.
                require(rc == 0, "EDITOR_EXIT")
                seen = tracker.verify(pids + receipt["pids"])
                with (bundle/"failed-editor.json").open("x") as target:
                    json.dump(dict(phase=key, tree=seen, state=observed.get("status"),
                                   version=observed.get("version"),
                                   steps=[e["step"] for e in receipt["events"]]),target)
            require(receipt["ok"], f"{key}_{receipt.get('code')}_driver_{receipt.get('line')}")
            require(receipt["version"] == pin["name"] and receipt["phase"] == key, "EDITOR_ID")
            pids.extend(receipt["pids"])
            report["phases"].append(receipt)
        require(rc == 0, "EDITOR_EXIT")
        report["exits"].append(dict(phase=phase, exit=rc, **tracker.verify(pids)))
        require(tree(public, root, writable, edited) == before, "UNAUTHORIZED_WRITE_" + phase)
        if writable:
            if mixed:
                require(edited[-1].read_bytes() == other, "OTHER_RESTORE")
            require(src.read_bytes() == fixtures["good"].encode(), "RESTORE")
        if phase == "mismatch":
            scenario.sdk.write_bytes(sdk)
        expected = 0 if phase in ("restricted", "edit", "mismatch") else 1
        require((len(marker.read_bytes()) if marker.exists() else 0) == expected, "PROBE_COUNT")
        print("G4 passed", phase, "remaining=0", flush=True)
    require(sha(cli) == report["cli_sha256"] and sha(product) == digest, "INPUT_CHANGED")
    report.update(untrusted_launches=0, incompatible_launches=1, unauthorized_writes=0)
    with (bundle / "receipt.json").open("x", encoding="utf8") as f:
        json.dump(report, f, sort_keys=True, indent=2)
    print("G4 totals", pin["name"], digest, len(phases)+1, "phases", len(phases), "clean exits")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", type=Path, required=True)
    options = ap.parse_args()
    if not __debug__:
        raise SystemExit("checks require Python assertions")
    try:
        with TemporaryDirectory(prefix="g4-") as tmp:
            exercise(Path(tmp).resolve(), options.bundle.resolve(strict=True))
    except Exception as error:
        # Never print editor output, launch arguments, local paths or service logs.
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        where = " ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-4:])
        import re
        why = str(error) if re.fullmatch(r"[A-Za-z0-9_ -]{1,100}", str(error)) else type(error).__name__
        raise SystemExit(f"G4 failed {where} {why}") from None
