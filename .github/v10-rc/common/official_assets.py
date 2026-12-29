"""One acquisition per native G0. Consumers verify the same immutable originals."""
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import runpy
import socket
import ssl
import stat
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.request

MANIFEST = "SHA256SUMS"
SOURCE = "core-s-0.8.0.tar.gz"
LIMIT = 128 << 20
KEYS = ("RUNNER_ENVIRONMENT", "CORE_G3_ASSETS")
READERS = {"binding": "check_migration.py", "layout": "check_layout.py",
           "methods": "check_semantics.py", "public97": "g5_public/check.py",
           "board08": "check_os.py"}
FAILURE = "official-error.json"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def expected(data, host):
    native = data["release"][host]
    return {MANIFEST: data["sums"], native["file"]: native["archive"], SOURCE: data["source"]}


def describe(data, host):
    return dict(path="official", files=expected(data, host), sdk=data["sdk_files"],
                mode="read-only", acquisition="local" if host == "darwin" else "hosted",
                max_requests=0 if host == "darwin" else 3, policy=data["asset_policy"])


def classify(error):
    if isinstance(error, urllib.error.HTTPError):
        return "http", int(error.code)
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    for t, name in [(TimeoutError, "timeout"), (socket.gaierror, "dns"), (ssl.SSLError, "tls"),
                    (ConnectionError, "connection"), (http.client.HTTPException, "transport"),
                    (PermissionError, "access"), (FileNotFoundError, "missing"),
                    (OSError, "io"), (AssertionError, "integrity"), (ValueError, "invalid")]:
        if isinstance(error, t):
            return name, None
    return "other", None


def lock_files(folder):
    for p in folder.iterdir():
        p.chmod(0o400)
    if os.name == "nt":
        # Owner-only read and traverse permissions on the directory and each file.
        subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", r"""
$ErrorActionPreference='Stop'
$user=[System.Security.Principal.WindowsIdentity]::GetCurrent().User
$dir=Get-Item -LiteralPath $env:CORE_LOCK_FOLDER
$items=@(Get-ChildItem -LiteralPath $dir.FullName -Force) + @($dir)
if ($items.Count -ne 4) {throw 'unexpected inventory'}
foreach ($item in $items) {
    if ($item.PSIsContainer) { $acl=[System.Security.AccessControl.DirectorySecurity]::new() }
    else { $acl=[System.Security.AccessControl.FileSecurity]::new() }
    $acl.SetAccessRuleProtection($true,$false)
    $acl.SetOwner($user)
    $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($user,'ReadAndExecute','Allow'))
    Set-Acl -LiteralPath $item.FullName -AclObject $acl
    $check=Get-Acl -LiteralPath $item.FullName
    $rules=$check.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])
    if (!$check.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $user.Value -or
        ($rules[0].FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::WriteData)) {throw 'invalid ACL'}
}
"""], check=True, env=dict(os.environ, CORE_LOCK_FOLDER=str(folder)), capture_output=True)
    else:
        folder.chmod(0o500)


def verify(folder, data, host, root):
    assert folder.resolve(strict=True) == folder and folder.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(folder.stat().st_mode) == 0o500
    pins = expected(data, host)
    assert set(p.name for p in folder.iterdir()) == set(pins)
    for name, digest in pins.items():
        f = folder / name
        assert f.resolve(strict=True) == f and f.is_file() and f.stat().st_nlink == 1
        assert not f.stat().st_mode & 0o222 and f.stat().st_size <= LIMIT and sha(f.read_bytes()) == digest
    lines = (folder / MANIFEST).read_text(encoding="ascii").splitlines()
    index = {p: s for s, p in (ln.split("  ", 1) for ln in lines)}
    assert len(lines) == len(index) == 8
    assert all(index[n] == v for n, v in pins.items() if n != MANIFEST)
    release = data["release"][host]
    exe = "cargo-core.exe" if host == "win32" else "cargo-core"
    assert index[release["triple"] + "/" + exe] == release["binary"]
    assert len(data["sdk_files"]) == 4
    with tarfile.open(folder / SOURCE, "r:gz") as tar:
        for key, digest in data["sdk_files"].items():
            member = tar.getmember("core-s-0.8.0/" + key)
            assert member.isfile()
            src = tar.extractfile(member).read()
            assert sha(src) == digest and src == (root / key).read_bytes()
    return describe(data, host)


def acquire(work, data, host, root):
    folder = work / "official"
    folder.mkdir(mode=0o700)
    role = "manifest"
    try:
        pins = expected(data, host)
        if host == "darwin":
            origin = Path(os.environ["CORE_G3_ASSETS"]).resolve(strict=True)
            assert "RUNNER_ENVIRONMENT" not in os.environ and origin != folder
        else:
            assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
            repo = tomllib.loads((root / "crates/cargo-core/Cargo.toml").read_text())["package"]["repository"]
            assert repo.startswith("https" + "://") and repo.endswith("/" + os.environ["GITHUB_REPOSITORY"])
        for (name, digest), role in zip(pins.items(), ("manifest", "native", "source"), strict=True):
            assert Path(name).name == name
            if host == "darwin":
                payload = (origin / name).read_bytes()
            else:
                with urllib.request.urlopen(repo + "/releases/download/v0.8.0/" + name, timeout=90) as response:
                    assert response.status == 200
                    payload = response.read(LIMIT + 1)
            assert 0 < len(payload) <= LIMIT and sha(payload) == digest
            if name == MANIFEST:
                lines = payload.decode("ascii").splitlines()
                index = {p:s for s,p in (ln.split("  ",1) for ln in lines)}
                assert len(lines) == len(index) == 8
                assert all(index[k] == h for k,h in pins.items() if k != MANIFEST)
            with (folder / name).open("xb") as out:
                out.write(payload)
        role = "seal"
        lock_files(folder)
        return verify(folder, data, host, root)
    except Exception as error:
        category, status = classify(error)
        record = dict(asset=role, category=category, http_status=status, attempt=1)
        with (work / FAILURE).open("x", encoding="ascii") as f:
            json.dump(record, f, sort_keys=True)
        print("G0-ASSET", role, category, status, flush=True)
        raise RuntimeError("G0 acquisition failed") from None


def offline(env, folder):
    child = dict(env, CORE_G3_ASSETS=str(folder))
    child.pop("RUNNER_ENVIRONMENT", None)
    return child


@contextlib.contextmanager
def local_read(folder):
    prior = {key: os.environ.get(key) for key in KEYS}
    try:
        os.environ["CORE_G3_ASSETS"] = str(folder)
        os.environ.pop("RUNNER_ENVIRONMENT", None)
        yield
    finally:
        for name, val in prior.items():
            if val is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = val


def mixed(script, argv, folder):
    """check_os also launches the editor. Scope only the unmodified reader call."""
    scripts = Path.cwd() / "scripts"
    assert Path(script).resolve() == scripts / "check_os.py"
    sys.path.insert(0, str(scripts))
    import published
    assert Path(published.__file__).resolve() == scripts / "published.py"
    target = published.published.__code__
    prior = tuple(os.environ.get(k) for k in KEYS)
    assert sys.getprofile() is None
    calls = []
    def event(frame, kind, unused):
        if frame.f_code is target:
            if kind == "call":
                assert not calls
                scope = local_read(folder)
                scope.__enter__()
                calls.append(scope)
            if kind == "return":
                calls[0].__exit__(None, None, None)
                calls.append(None)
                sys.setprofile(None)
    sys.argv = [script, *argv]
    sys.setprofile(event)
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        sys.setprofile(None)
        if len(calls) == 1:
            calls[0].__exit__(None, None, None)
        assert tuple(os.environ.get(k) for k in KEYS) == prior
    assert len(calls) == 2


def command(stage, argv, folder, env):
    if stage not in READERS and stage != "cost":
        return argv, env
    if stage != "cost":
        assert Path(argv[2]).resolve() == Path.cwd() / "scripts" / READERS[stage]
    if stage == "board08":
        return [*argv[:2], str(Path(__file__).resolve()), str(folder), *argv[2:]], env
    return argv, offline(env, folder)


if __name__ == "__main__":
    assert __debug__
    mixed(sys.argv[2], sys.argv[3:], Path(sys.argv[1]).resolve(strict=True))
