"""Committed-only strict gate. Run this trusted copy with python -IB, never from the PR."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib

BROKER = Path(__file__).resolve().parents[1] / "skills/core-rust/scripts/agent.py"
PUBLIC = runpy.run_path(str(BROKER))
STATES = ("NO_REGRESSION", "REGRESSION", "INCOMPARABLE", "ERROR")
VS = "v1.0"
CANDIDATE = "cargo-core.exe" if os.name == "nt" else "cargo-core"
SHA = r"[0-9a-f]{40}"


def require(ok):
    if not ok:
        raise ValueError("gate precondition")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def combine(codes):
    require(codes and all(type(c) is int and c in range(4) for c in codes))
    return next(c for c in (3, 1, 2, 0) if c in codes)


def read_grant(root, name, pin):
    """Bind the path AND bytes to an independent approval, including after diff."""
    if name is None and pin is None:
        return None
    require(name and pin and re.fullmatch(r"[a-f0-9]{64}", pin))
    p = Path(name)
    require(p.is_absolute() and ".." not in p.parts and not p.is_relative_to(root))
    for component in (*reversed(p.parents), p):
        s = component.lstat()
        require(not stat.S_ISLNK(s.st_mode) and not getattr(s, "st_file_attributes", 0) & 0x400)
    require(p.resolve(strict=True) == p and not p.samefile(root))
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 65536)
    with p.open("rb") as f:
        require(os.path.samestat(s, os.fstat(f.fileno())))
        data = f.read(65537)
    require(len(data) == s.st_size and digest(data) == pin and os.path.samestat(s, p.lstat()))
    return data, s.st_dev, s.st_ino, s.st_ctime_ns


def environment():
    # No titles, tokens, wrapper variables, Cargo aliases or Git controls from the event.
    allow = ("PATH HOME USERPROFILE CARGO_HOME RUSTUP_HOME RUSTUP_TOOLCHAIN TEMP TMP TMPDIR "
             "SYSTEMROOT WINDIR PATHEXT COMSPEC LANG LC_ALL SDKROOT LOCALAPPDATA PROGRAMFILES "
             "PROGRAMFILES(X86) PROGRAMW6432 LIB LIBPATH INCLUDE VCTOOLSINSTALLDIR").split()
    env = {k: v for k, v in os.environ.items() if k.upper() in allow}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               CARGO_NET_OFFLINE="true")
    return env


def run(args, repo, env):
    return subprocess.run(args, cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=300, check=False)


def git(repo, env, *args):
    p = run(["git", "--no-optional-locks", "--no-replace-objects", *args], repo, env)
    require(p.returncode == 0)
    return p.stdout


def verify_inputs(repo, env, ids, manifest):
    """Fail closed outside an audited leaf library. Never check out the head."""
    require(len(ids) == 2 and all(re.fullmatch(SHA, oid) for oid in ids))
    require(re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*Cargo\.toml", manifest))
    require((repo / ".git").is_dir() and not (repo / ".git").is_symlink())
    require(git(repo, env, "rev-parse", "--is-shallow-repository").strip() == b"false")
    for oid in ids:
        require(git(repo, env, "cat-file", "-t", oid).strip() == b"commit")
    package = tomllib.loads(git(repo, env, "show", ids[0] + ":" + manifest).decode())
    require("package" in package and package["package"].get("build", False) is False)
    lib = package.get("lib", {})
    require(not lib.get("proc-macro") and not lib.get("proc_macro")
            and "proc-macro" not in lib.get("crate-type", []))
    folder = PurePosixPath(manifest).parent
    require(not git(repo, env, "ls-tree", ids[0], "--", str(folder / "build.rs")))
    raw = git(repo, env, "diff", "--raw", "-z", "--no-ext-diff", "--no-textconv",
              "--no-renames", *ids, "--")
    pairs = raw.split(b"\0")
    require(pairs.pop() == b"" and len(pairs) % 2 == 0)
    for meta, path in zip(pairs[::2], pairs[1::2]):
        require(meta.startswith(b":100644 100644 ") and meta.endswith(b" M"))
        name = path.decode("ascii")
        prefix = str(folder / "src") + "/"
        require(name.startswith(prefix) and re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.rs",
                                                        name[len(prefix):]))
        require(PurePosixPath(name).name.lower() != "build.rs")


def gate(root, ids, manifest, tool, approval, policy=None, pin=None):
    """Return the original code and an allowlisted projection. No raw output is forwarded."""
    root = root.resolve(strict=True)
    env = environment()
    require(tool.is_absolute() and not tool.resolve(strict=True).is_relative_to(root))
    require(tool.name == CANDIDATE and not tool.is_symlink() and digest(tool.read_bytes()) == approval)
    cargo = Path(shutil.which("cargo")).absolute()
    require(not cargo.resolve(strict=True).is_relative_to(root))
    env["PATH"] = str(tool.parent) + os.pathsep + env["PATH"]
    # Cargo first searches its own bin directory. Reject an ambiguous executable.
    home = Path(env.get("CARGO_HOME", Path.home() / ".cargo"))
    installed = home / "bin" / CANDIDATE
    require(not installed.exists() or installed.samefile(tool))
    grant = read_grant(root, policy, pin)
    verify_inputs(root, env, ids, manifest)
    with tempfile.TemporaryDirectory(prefix="core-pr-") as lab:
        lab = Path(lab).resolve()
        require(not lab.is_relative_to(root))
        rules = {"symbols": set()}
        if grant:
            # Parse only the private copy of the pinned bytes. Neither Cargo nor the
            # original broker ever re-opens a path that could have changed target.
            locked = lab / "policy.json"
            locked.write_bytes(grant[0])
            rules = PUBLIC["policy"](locked, True)
        # Empty worktree, no PR index, local configuration, hooks or Cargo aliases.
        repo = lab / "subject"
        repo.mkdir()
        git(repo, env, "init", "--quiet", "--template=")
        objects = (root / ".git/objects").resolve(strict=True)
        require(objects.is_relative_to(root) and not {"\r", "\n"}.intersection(str(objects)))
        (repo / ".git/objects/info").mkdir(exist_ok=True)
        (repo / ".git/objects/info/alternates").write_bytes((objects.as_posix() + "\n").encode())
        args = [cargo, "core", "diff", "--base", ids[0], "--head", ids[1],
                "--manifest-path", manifest, "--rules", VS]
        pr = run([*args, "--pr"], repo, env)
        code = pr.returncode  # Capture before decoding, filtering or writing anything.
        require(code in range(4))
        require(pr.stdout.splitlines()[:1] == [("### Core S · " + STATES[code]).encode()])
        # --json and --pr are mutually exclusive. Cross-check the same immutable
        # objects to retain incompleteness even for a confirmed regression.
        raw = run([*args, "--json"], repo, env)
        require(raw.returncode == code)
        doc = PUBLIC["decode"](raw.stdout)
        view = PUBLIC["diff_projection"](doc, ids, rules, code, VS)
        incomplete = bool(doc["incomplete"]) or doc["graph_complete"] is not True
        require(combine([3 if code == 3 else 0, 2 if incomplete else 0,
                         1 if any(row["regressions"] for row in doc["records"]) else 0]) == code)
        require(grant == read_grant(root, policy, pin) and digest(tool.read_bytes()) == approval)
        return code, view, incomplete


def summary(code, view=None, incomplete=False):
    lines = ["### Core S · " + STATES[code], "", f"Committed revisions only · {VS} · L2 not run"]
    if incomplete and code == 1:
        lines.append("Evidence incomplete")
    for row in (view or {}).get("changes", []):
        require(PUBLIC["valid"](PUBLIC["SYMBOL"], row["symbol"]))
        require(row["reason"] in PUBLIC["DIFF_REASONS"][row["layer"]])
        lines.append("- \x60{symbol}\x60 · \x60{layer}\x60 · \x60{reason}\x60".format(**row))
    return "\n".join(lines) + "\n"


def main():
    try:
        e = os.environ
        if "GITHUB_ACTIONS" in e:
            require(e.get("GITHUB_EVENT_NAME") == "pull_request" and
                    e.get("GITHUB_WORKFLOW_REF") == e.get("CORE_REQUIRED_WORKFLOW") and
                    e.get("CORE_REQUIRED_WORKFLOW") and
                    e.get("CORE_REVIEWED_BASE") == e["BASE_SHA"])
        code, view, incomplete = gate(Path.cwd(), [e["BASE_SHA"], e["HEAD_SHA"]],
                                      e.get("CORE_MANIFEST", "Cargo.toml"), Path(e["CORE_CLI"]),
                                      e["CORE_CLI_SHA256"], e.get("CORE_PUBLIC_POLICY"),
                                      e.get("CORE_POLICY_SHA256"))
        text = summary(code, view, incomplete)
    except Exception:
        code, text = 3, summary(3)
    # Pipe encoding depends on the Windows code page. The public wire is always UTF-8/LF.
    sys.stdout.buffer.write(text.encode("utf-8"))
    return code


if __name__ == "__main__":
    sys.exit(main())
