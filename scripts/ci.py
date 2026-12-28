"""Run the same release checks with native paths on all GitHub runners."""
import os
from pathlib import Path
import subprocess
import sys

from e2e import EXAMPLES, ROOT

DEMOS = list(EXAMPLES)


def call(*args, cwd=ROOT):
    print("+", *args, flush=True)
    subprocess.run(args, cwd=cwd, check=True)


def lint_test(cwd):
    call("cargo", "fmt", "--all", "--check", cwd=cwd)
    call("cargo", "clippy", "--workspace", "--all-targets", "--frozen", "--", "-D", "warnings", cwd=cwd)
    call("cargo", "test", "--workspace", "--frozen", cwd=cwd)


def prepare():
    call("rustup", "toolchain", "install", "stable", "--profile", "minimal", "--component", "clippy",
         "--component", "rustfmt")
    call("rustup", "default", "stable")
    info = subprocess.check_output(["rustc", "-Vv"], text=True)
    print(info, sys.version, flush=True)
    if os.name == "nt" and "host: x86_64-pc-windows-msvc" not in info:
        raise RuntimeError("expected Windows x64 MSVC")
    call("cargo", "-V")
    os.environ["CARGO_HOME"] = str(Path(os.environ["RUNNER_TEMP"]) / "core-cargo")
    for cwd in [ROOT] + [ROOT / "examples" / name for name in DEMOS + ["invoice-import"]]:
        call("cargo", "fetch", "--locked", cwd=cwd)
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as out:
        print("CARGO_HOME=" + os.environ["CARGO_HOME"], "CARGO_NET_OFFLINE=true",
              "PYTHONUTF8=1", "PYTHONDONTWRITEBYTECODE=1", sep="\n", file=out)


def install():
    dest = Path(os.environ["RUNNER_TEMP"]) / "core-install"
    # Keep developer paths out of the distributed executable, including panic sites.
    roots = [Path.home(), Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")),
             Path(os.environ["RUNNER_TEMP"]), ROOT]
    flags = [f"--remap-path-prefix={src.resolve()}={label}"
             for src, label in zip(roots, ("home", "cargo", "build", "core-s"))]
    env = dict(os.environ, CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags))
    subprocess.run(["cargo", "install", "--locked", "--offline", "--path", "crates/cargo-core",
                    "--root", dest], cwd=ROOT, check=True, env=env)
    with open(os.environ["GITHUB_PATH"], "a", encoding="utf-8") as out:
        print(dest / "bin", file=out)


def demos():
    for name in DEMOS:
        cwd = ROOT / "examples" / name
        lint_test(cwd)
        call("cargo", "core", "check", "--json", cwd=cwd)
        call(sys.executable, "-B", "scripts/e2e.py", name)
        call(sys.executable, "-B", "scripts/e2e.py", name, "--rules", "v0.2")
        call(sys.executable, "-B", "scripts/e2e.py", name, "--rules", "v0.3")
        call(sys.executable, "-B", "scripts/e2e.py", name, "--rules", "v0.4")
        call(sys.executable, "-B", "scripts/e2e.py", name, "--rules", "v0.5")
        call(sys.executable, "-B", "scripts/e2e.py", name, "--rules", "v0.6")
    call("git", "diff", "--exit-code")


def history():
    # Each process has an independent project, Cargo home and target directory.
    def run_version(version):
        call(sys.executable, "-B", "scripts/regress.py", "--rules", version)
    # A failed version must prevent every later heavy job from starting.
    for version in ("v0.1", "v0.2", "v0.3", "v0.4"):
        run_version(version)


if __name__ == "__main__":
    steps = {"prepare": prepare, "lint": lambda: lint_test(ROOT), "install": install, "demos": demos, "history": history}
    steps[sys.argv[1]]()
