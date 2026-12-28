#!/usr/bin/env python3
"""Exercise the installed cargo subcommand in disposable, standalone workspaces."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = {
    "starter": ("src/lib.rs", "meter::spend"),
    "queue-demo": ("queue/src/lib.rs", "queue::cancel"),
    "file-link": ("transfer/src/lib.rs", "transfer::admit"),
    "credit": ("wallet/src/lib.rs", "wallet::post"),
}


def require(test, reason):
    if not test:
        raise RuntimeError(reason)


def swap(text, before, after):
    require(text.count(before) == 1, "the controlled edit no longer matches the example")
    return text.replace(before, after)


def stage(folder, name):
    work = folder / "examples" / name
    ignore = shutil.ignore_patterns("target", ".git", "__pycache__")
    shutil.copytree(ROOT / "examples" / name, work, ignore=ignore)
    for sdk in ("core-contracts", "core-spec"):
        shutil.copytree(ROOT / "crates" / sdk, folder / "crates" / sdk, ignore=ignore)
    return work


class Trial:
    def __init__(self, folder, name, rules=None):
        self.rules = rules
        self.name = name
        self.work = stage(folder, name)
        path, self.symbol = EXAMPLES[name]
        self.src = self.work / path
        self.original = self.src.read_text()
        self.env = dict(os.environ, CARGO_NET_OFFLINE="true", CARGO_TARGET_DIR=str(folder / "target"))

    def cargo(self, *args, rc=0):
        p = subprocess.run(["cargo", *args], env=self.env, cwd=self.work,
                           capture_output=True, timeout=300)
        if p.returncode != rc:
            raise RuntimeError(f"{self.name} {args} expected {rc}, got {p.returncode}\n"
                               + (p.stdout + p.stderr).decode(errors="replace")[-2500:])
        return p.stdout

    def core(self, *args, rc=0):
        selected = ["--rules", self.rules] if self.rules and "--rules" not in args else []
        return json.loads(self.cargo("core", *args, *selected, "--json", rc=rc))

    def verify(self, rc=0):
        return self.core("verify", self.symbol, "--seed", "7", rc=rc)

    def faults(self):
        good = self.original
        path = self.src
        if self.name == "file-link":
            release = "        leases::release_file(file, plan);"
            record = "        leases::record(plan, 2);"
            # The same event is visible to ordinary tests, but the file is still owed.
            bad = swap(good, release, record)
            return path, bad, "MUST_EXIT", swap(good, release, record + "\n" + release)
        if self.name == "queue-demo":
            bad = swap(good, "        permit::restore(guard, log);\n        return Err(2);",
                       "        return Err(2);")
            defect = swap(good, "        permit::restore(guard, log);\n        return Err(2);",
                          "        permit::restore(guard, log);\n        slot.deadline = 0;\n        return Err(2);")
            return path, bad, "MUST_EXIT", defect
        if self.name == "credit":
            path = self.work / "amount/src/lib.rs"
            bad = swap(path.read_text(), "Ok(current + 1)", "let _trace = Box::new(current); Ok(current + 1)")
            return path, bad, "ALLOC", swap(good, "            account.revision = expected;", "")
        bad = swap(good, "let next =", "let _log = Box::new(amount); let next =")
        return path, bad, "ALLOC", swap(good, "return Err(1);", "meter.remaining = 0; return Err(1);")

    def exercise(self):
        check = self.core("check")
        require(check["status"] == "PASS" and check["coverage"]["unknown"] == 0, "baseline")
        snap = check["snapshot"]
        for query in ("query", "impact"):
            self.core(query, self.symbol, "--snapshot", snap)
        path, static, code, semantic = self.faults()
        saved = path.read_bytes()
        path.write_text(static)
        if self.name in ("file-link", "credit", "starter"):
            self.cargo("test", "--workspace", "--frozen")
            print(self.name, "cargo test PASS on static defect", flush=True)
        report = self.core("check", rc=1)
        diag = next(d for d in report["diagnostics"] if d["code"] == code)
        operations = diag.get("available_operations", [])
        if self.name == "file-link":
            require([op["symbol"] for op in operations] == ["leases::release_file"], "candidate")
            require(operations[0]["arguments"] == ["file", "plan"], "binding")
        print(self.name, code, json.dumps(operations), flush=True)
        require(self.verify(1)["l2"]["status"] == "NOT_RUN", "L2 ran without L1")
        require(self.core("query", self.symbol, "--snapshot", snap, rc=2)["status"] == "STALE", "stale")
        path.write_bytes(saved)
        self.src.write_bytes(semantic.encode())
        defect = self.verify(1)
        require(defect["status"] == "COUNTEREXAMPLE" and defect["l1"]["status"] == "PASS", "L2")
        ce = defect["l2"]["counterexample"]
        case_id = defect["l2"]["ce_id"]
        if self.name == "starter":
            other = "v0.3" if self.rules == "v0.2" else "v0.2"
            cross = self.core("replay", case_id, "--rules", other, rc=2)
            require(cross["l2"]["reason"] == "REPLAY_BINDING_CHANGED", "cross-rules replay")
        minimum = ce["minimal"]
        require(ce["shrink"]["confirmed"] and ce["shrink"]["shortlex_minimum"], "minimality")
        require(minimum["failure"]["root"] == ce["original"]["failure"]["root"], "origin changed")
        if self.name == "file-link":
            require(minimum["failure"]["observation"]["actual"]["release"] == [1, 2, 2], "double event")
        print(self.name, "COUNTEREXAMPLE", minimum["sequence"], minimum["failure"]["root"]["rule"], flush=True)
        require(self.core("replay", case_id, rc=1)["l2"]["reproduced"], "reproduction")
        self.src.write_bytes(self.original.encode())
        self.core("check")
        fixed = self.core("replay", case_id)
        require(fixed["status"] == "BOUNDED_PASS" and fixed["l2"]["ce_id"] == case_id, "replay")
        full = self.verify()
        require(full["status"] == "BOUNDED_PASS", "full regression")
        totals = {self.symbol: full["l2"]["attempts"]}
        remaining = {
            "queue-demo": ("queue::claim", "queue::ack", "queue::expire"),
            "credit": ("wallet::reserve", "wallet::commit", "wallet::cancel"),
        }
        for symbol in remaining.get(self.name, ()):
            verified = self.core("verify", symbol, "--seed", "7")
            require(verified["status"] == "BOUNDED_PASS", symbol)
            totals[symbol] = verified["l2"]["attempts"]
        self.cargo("test", "--workspace", "--frozen")
        roots, inputs, steps = {
            "starter": (1, {"meter::spend": 340}, 1),
            "queue-demo": (8, dict.fromkeys(("queue::cancel", "queue::claim", "queue::ack",
                                              "queue::expire"), 6430), 2),
            "file-link": (6, {"transfer::admit": 340}, 1),
            "credit": (8, dict.fromkeys(("wallet::post", "wallet::reserve", "wallet::commit",
                                          "wallet::cancel"), 5475), 1),
        }[self.name]
        require(check["coverage"] == dict(roots=roots, checked=roots, unknown=0), "coverage drift")
        require(totals == inputs and len(minimum["sequence"]) == steps, "domain/shrink drift")
        print(self.rules or "default", self.name, "replay BOUNDED_PASS", "roots", check["coverage"]["roots"],
              "attempts", totals, "minimal steps", len(minimum["sequence"]), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=EXAMPLES, nargs="?", help="omit to run all four projects")
    parser.add_argument("--rules", choices=("v0.2", "v0.3", "v0.4", "v0.5", "v0.6", "v0.8"))
    args = parser.parse_args()
    for name in ([args.name] if args.name else EXAMPLES):
        with tempfile.TemporaryDirectory(prefix="core-demo-") as tmp:
            Trial(Path(tmp).resolve(), name, args.rules).exercise()


if __name__ == "__main__":
    main()
