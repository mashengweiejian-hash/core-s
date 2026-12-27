"""Offline preparation and irreversible evidence boundaries. No production runner."""
import hashlib
import json
import math
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_diff import files, assert_unchanged


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def physical(path):
    require(path.is_absolute() and path.resolve(strict=True) == path and not path.is_symlink(),
            "noncanonical input")
    return path


def writable(folder):
    info = physical(folder).stat()
    require(folder.is_dir() and info.st_mode & stat.S_IWUSR and os.access(folder, os.W_OK),
            "invalid parent")
    if os.name != "nt":
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "private parent required")
    # Check the actual ACL as well, including on Windows.
    with tempfile.TemporaryFile(dir=folder) as out:
        out.write(b"probe")
        out.flush()


def preflight(root, scratch, receipt, sdk, pins):
    """Only disposable shadows are written. Identity comes from reviewed file hashes."""
    writable(root.parent)
    writable(scratch)
    require(not os.path.lexists(root) and not os.path.lexists(receipt)
            and receipt.parent == root and receipt.name == "result.json", "nonempty target")
    require(root.parent.stat().st_dev == scratch.stat().st_dev
            and not scratch.is_relative_to(root), "different volumes")
    require({"tool", "offline", "sdk"} <= set(pins), "missing pin")
    require(physical(sdk).is_dir() and pins["sdk"][0].is_relative_to(sdk)
            and not scratch.is_relative_to(sdk) and not sdk.is_relative_to(scratch), "SDK")
    for name, (path, expected) in pins.items():
        require(physical(path).is_file() and digest(path) == expected, "input mismatch")
        if name == "tool":
            require(os.access(path, os.X_OK), "not executable")
    with tempfile.TemporaryDirectory(dir=scratch) as shadow:
        test = Path(shadow) / receipt.name
        with test.open("xb") as stream:
            stream.write(b"probe")
    require(not os.path.lexists(root), "output race")
    return hashlib.sha256(json.dumps({k: v[1] for k, v in pins.items()},
                                     sort_keys=True).encode()).hexdigest()


def artifact(events, package_id, target, build_root, *, leaf=None):
    """Bind one binary or one build-script output to its package and profile tree."""
    base = physical(build_root)
    if leaf is None:
        items = [Path(e["executable"]) for e in events
                 if e.get("reason") == "compiler-artifact" and e.get("package_id") == package_id
                 and e["target"]["name"] == target and "bin" in e["target"]["kind"]
                 and e.get("executable")]
    else:
        require(leaf and Path(leaf).name == leaf and leaf not in (".", ".."), "invalid filename")
        base = physical(base / "build")
        items = [Path(e["out_dir"]) / leaf for e in events
                 if e.get("reason") == "build-script-executed" and e.get("package_id") == package_id]
    require(len(items) == 1 and physical(items[0]).is_file()
            and items[0].is_relative_to(base), "wrong Cargo artifact")
    return items[0]


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
         "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", *args],
        cwd=repo, env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull),
        stderr=subprocess.PIPE, timeout=15)


def observe(repo, command):
    """Call only with a private log sink. Never forward raw path differences to CI."""
    before = files(repo)
    result = command()
    assert_unchanged(before, files(repo), result.returncode)
    return result


def stop(root, phase, reason):
    require(all(re.fullmatch("[a-zA-Z0-9-]{1,80}", field) for field in (phase, reason)), "STOP fields")
    if os.path.lexists(root / "STOP"):
        return False
    try:
        with (root / "STOP").open("x", encoding="ascii") as out:
            out.write(f"HOLD {phase} {reason}\n")
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        return False
    return True


def activity(timeout):
    """Numeric rows only. No process names, paths, arguments or environment."""
    if os.name == "nt":
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
               "$ErrorActionPreference='Stop'; Get-CimInstance Win32_PerfFormattedData_PerfProc_Process"
               " | ForEach-Object {if ($_.IDProcess -gt 0) {"
               "'{0} {1} {2}' -f $_.IDProcess,$_.CreatingProcessID,$_.PercentProcessorTime}}"]
    else:
        cmd = ["ps", "-axo", "pid=,ppid=,pcpu="]
    data = subprocess.check_output(cmd, timeout=timeout, stderr=subprocess.PIPE,
                                   text=True, env=dict(os.environ, LC_ALL="C"))
    return [(int(p), int(pp), float(cpu)) for p, pp, cpu in
            (line.split() for line in data.splitlines())]


def busy(rows, owner, competing=None):
    by_pid = {pid: (parent, usage) for pid, parent, usage in rows}
    require(owner in by_pid and len(rows) == len(by_pid), "invalid process sample")

    def descendants(roots):
        members = set(roots)
        while True:
            n = len(members)
            members.update(pid for pid, (parent, _) in by_pid.items() if parent in members)
            if len(members) == n:
                return members

    candidates = set(by_pid) if competing is None else descendants(competing(rows))
    candidates.difference_update(descendants([owner]))
    require(all(math.isfinite(cpu) and cpu >= 0 for _, cpu in by_pid.values()), "invalid CPU")
    # A zero-CPU wrapper confers no exemption on any other process.
    return sum(cpu > 0 for pid, (_, cpu) in by_pid.items() if pid in candidates and pid > 0)


def quiet(root, label, check, *, sample=activity, competing=None, clock=time.monotonic, sleep=time.sleep):
    steady = 0
    deadline = clock() + 1200
    cost = label == "cost"

    def emit(event, **data):
        with (root / "quiet.jsonl").open("a", encoding="ascii") as out:
            print(json.dumps(dict(event=event, **data)), file=out)

    def remaining():
        seconds = deadline - clock()
        if cost and seconds <= 0:
            stop(root, "cost-wait", "timeout")
            emit("cost-wait", timeout=True)
            raise TimeoutError("cost-wait")
        return min(3, max(seconds, 0.001))

    while True:
        check()
        limit = remaining()
        try:
            count = busy(sample(limit), os.getpid(), competing)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, RuntimeError):
            count = None
        steady = steady + 1 if count == 0 else 0
        emit("cost-wait" if cost else "observe", active=count, steady=steady)
        if not cost:
            return
        check()
        limit = remaining()
        if steady == 3:
            return
        sleep(min(1, limit))


def inventory(root):
    paths = sorted(root.rglob("*"))
    require(all(not p.is_symlink() and (p.is_dir() or p.is_file() and p.stat().st_nlink == 1)
                for p in paths), "invalid archive member")
    return paths


def verify_hold(root):
    paths = inventory(root)
    listing = root / "SHA256SUMS"
    actual = "".join(f"{digest(p)}  {p.relative_to(root).as_posix()}\n"
                     for p in paths if p.is_file() and p != listing)
    require(all(p.is_file() for p in paths) and (root / "START").is_file()
            and (root / "STOP").is_file() and (root / "result.json").is_file()
            and listing.read_bytes() == actual.encode(), "incomplete HOLD")
    record = json.loads((root / "result.json").read_bytes())
    require(record["verdict"] == "HOLD" and record["identity"] == (root / "START").read_text().strip(),
            "wrong HOLD identity")
    # NTFS read-only is meaningful for files only. Reject extra directories above.
    require(all(not p.stat().st_mode & 0o222 for p in [*paths, root]
                if p.is_file() or os.name != "nt"), "writable HOLD")
    return digest(listing)


def seal_hold(root):
    require((root / "STOP").is_file(), "missing failure")
    paths = inventory(root)
    listing = root / "SHA256SUMS"
    with listing.open("xb") as out:
        for p in paths:
            if p.is_file():
                out.write(f"{digest(p)}  {p.relative_to(root).as_posix()}\n".encode())
    for p in [listing, *reversed(paths), root]:
        p.chmod(0o500 if p.is_dir() else 0o400)
    return verify_hold(root)
