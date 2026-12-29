"""Native, isolated public installation and migration checks."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "scripts"))
from e2e import Trial, EXAMPLES

def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()

def main(root, action, *args):
    exe = Path(shutil.which("cargo-core")).resolve(strict=True)
    assert __debug__ and sha(exe) == os.environ["RC_BINARY"] and os.environ["CARGO_NET_OFFLINE"] == "true"
    if action == "stats":
        trial = Trial(root, "starter", args[0])
        cold = trial.core("check", "--cold", "--stats")
        warm = trial.core("check", "--stats")
        for d in (cold, warm):
            assert d["rules"] == args[0] and d["status"] == "PASS" and d["snapshot"] == cold["snapshot"]
            assert d["coverage"] == dict(roots=1, checked=1, unknown=0)
        print("same configuration", args[0], cold["snapshot"])
    elif action == "archive":
        import check_migration as g3
        old = Path(args[0]).resolve(strict=True)
        assert sha(old) == os.environ["RC_PUBLISHED"] != sha(exe)
        g3.migrate(root, exe, old)
    elif action == "demos":
        import ci
        assert len(EXAMPLES) == 4
        for name in EXAMPLES:
            work = ROOT/"examples"/name
            ci.lint_test(work)
            ci.call("cargo", "core", "check", "--json", cwd=work)
            if name != "starter":
                ci.call(sys.executable,"-Bu","scripts/e2e.py", name)
            if name not in ("credit", "file-link"):
                ci.call(sys.executable,"-Bu","scripts/e2e.py", name, "--rules", "v1.0")
        ci.call("git", "diff", "--exit-code")
    elif action == "packages":
        import package_check
        package_check.check(root)
        client = root/"consumer"
        binary = root/"install/bin"/exe.name
        assert binary.is_file()
        env = dict(os.environ, CARGO_HOME=str(root/"cargo"), CARGO_TARGET_DIR=str(root/"consumer-target"),
                   PATH=str(binary.parent)+os.pathsep+os.environ["PATH"])
        for rule in ("v0.8","v1.0"):
            for cmd, status in ((["check"],"PASS"),(["verify","meter::spend","--seed","7"],"BOUNDED_PASS")):
                d = json.loads(sp.check_output([binary,*cmd,"--rules",rule,"--json"],cwd=client,env=env))
                assert d["rules"] == rule and d["status"] == status
                if len(cmd)>1:
                    assert d["l2"]["attempts"] == 340
                print("explicit consumer",rule,cmd[0],status)
    elif action == "installed":
        installed = Path(args[0])/exe.name
        assert sha(installed) == sha(exe) == sha(Path(args[1]))
        os.environ["PATH"] = args[0]+os.pathsep+os.environ["PATH"]
        assert installed.samefile(shutil.which("cargo-core"))
        for rule in ("v0.8","v1.0"):
            Trial(root/rule, "starter", rule).exercise()
    else:
        raise ValueError("unknown native command")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp).resolve(), *sys.argv[1:])
