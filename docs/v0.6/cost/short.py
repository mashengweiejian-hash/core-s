"""G5 development check only. Four edited pairs, no RC or warm timing series."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from check import HERE, ROOT, inputs, prepare, require, sha

RULES = {"A": "v0.5", "B": "v0.6"}
ORDERS = {"starter": ("AB", "BA"), "concrete": ("BA", "AB")}
MANIFEST = HERE / "frozen.json"


class Site:
    """One isolated SDK, Cargo home, target and proof store per binary and input."""

    def __init__(self, base, name, case, side, cli, digest):
        base.mkdir()
        self.env = prepare(base, cli)
        self.app = base / "examples" / name
        self.base, self.case, self.side = base, case, side
        self.digest = digest
        self.original = None
        self.edited = None
        self.checks = 0
        self.extra_compilations = 0
        self.pools = 0
        self.tools = None
        files = inputs(name)
        require(set(files) == set(case["files"]), "input list drift")
        for key, data in files.items():
            path = self.app / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.source = self.app / "src/lib.rs"
        self.clean = files["src/lib.rs"]
        old, new = (part.encode() for part in case["edit"])
        require(self.clean.count(old) == 1, "edit anchor")
        self.changed = self.clean.replace(old, new)
        require(hashlib.sha256(self.changed).hexdigest() == case["edited_sha256"], "edit drift")
        self.original = self.check("initial")["snapshot"]
        self.check("warm")

    def inspect(self, doc):
        # Read evidence only after stopping the timer. A version label alone
        # does not identify the executable or the effective Cargo selection.
        state, = (self.base / "target/core/v1").glob("*/state.json")
        payload = json.loads(state.read_bytes())["payload"]
        require(payload["schema"] == "core.cache.v1" and payload["status"] == "PASS"
                and payload["snapshot"] == doc["snapshot"], "wrong proof generation")
        tools = payload["binding"]["tools"]
        rule = RULES[self.side]
        require(tools["binary"] == self.digest and tools["rules"] == rule and tools["engine"] == "0.5.0"
                and tools["select"] == dict(rules=rule, target=None, package=None, features=[], profile="dev"),
                "CLI or selection mismatch")
        if self.tools is not None:
            require(self.tools == tools, "toolchain changed")
        self.tools = tools
        db = payload["database"]
        root = self.case["root"]
        require(set(db["ledger"]["roots"]) == {root}
                and db["symbols"][root]["evidence"] == "verified", "root not independently proved")
        # Option<u8>::unwrap_or is a standard summary. It does not create a
        # user-generic instance in the engine's local instance ledger.
        return sum(len(row.get("instances", {})) for row in db["symbols"].values())

    def check(self, phase):
        edited = phase == "edit"
        expected = self.case["files"].copy()
        if edited:
            expected["src/lib.rs"] = self.case["edited_sha256"]
        require(all(sha(self.app / key) == value for key, value in expected.items()), "input drift")
        rule = RULES[self.side]
        args = ["cargo", "core", "check", "--rules", rule, "--schema", "core.agent.v2",
                "--json", "--stats", "--preview-stats"]
        start = time.perf_counter_ns() if edited else None
        p = subprocess.run(args, cwd=self.app, env=self.env, capture_output=True, timeout=300)
        elapsed = time.perf_counter_ns() - start if edited else None
        require(p.returncode == 0, f"{self.side} {phase} failed with exit {p.returncode}")
        doc = json.loads(p.stdout)
        root, visited = self.case["root"], sorted(self.case["visited"])
        require(doc["schema"] == "core.agent.v2" and doc["command"] == "check"
                and doc.get("rules") == (rule if self.side == "B" else None)
                and doc["status"] == "PASS" and doc["coverage"] == {
                    "roots": 1, "checked": len(visited), "unknown": 0}, "strict verdict")
        stats = doc["cache"]
        advice = {k: stats["advice"][k] for k in ("attempts", "cargo_checks", "adapter_builds")}
        require(stats["published"] and not stats.get("previews") and doc["preview_cache"] == []
                and all(value == 0 for value in advice.values()), "preview work on PASS")
        self.extra_compilations += advice["cargo_checks"] + advice["adapter_builds"]
        self.pools += any((self.base / "owner" / path).exists()
                          for path in (".core-s-pins-v1", ".core-s-material-v1"))
        require(not self.pools, "preview pool created")
        snap = doc["snapshot"]
        if phase == "warm":
            require(stats["read"] == "same" and stats["reused"] == {root: "footprint"}
                    and not stats["executed"] and not stats["invalidated"], "no direct footprint hit")
        else:
            require(stats["executed"] == [root] and stats["visited"] == visited
                    and not stats["reused"], "missing reanalysis")
            if phase != "initial":
                require(stats["read"] == "changed" and set(stats["invalidated"]) == set(visited),
                        "wrong invalidation scope")
        if edited:
            require(snap != self.original and self.edited in (None, snap), "edit not stable")
            self.edited = snap
        elif phase != "initial":
            require(snap == self.original, "original snapshot drift")
        instances = self.inspect(doc)
        require(all(sha(self.app / key) == value for key, value in expected.items()), "input modified")
        self.checks += 1
        return dict(snapshot=snap, ns=elapsed, local_instances=instances, executed=stats["executed"],
                    visited=stats["visited"], invalidated=stats["invalidated"], advice=advice,
                    preview_rows=len(doc["preview_cache"]))

    def sample(self):
        self.source.write_bytes(self.changed)
        try:
            result = self.check("edit")
        finally:
            self.source.write_bytes(self.clean)
        self.check("restore")
        return result


def measure(name, case, binaries, hashes):
    with tempfile.TemporaryDirectory(prefix="g5-edit-") as tmp:
        base = Path(tmp).resolve(strict=True)
        sites = {s: Site(base / s, name, case, s, cli, hashes[s]) for s, cli in binaries.items()}
        tools = {s: site.tools for s, site in sites.items()}
        for key in ("host", "compiler", "cargo", "cfg", "flags"):
            require(tools["A"][key] == tools["B"][key], f"toolchain mismatch: {key}")
        pairs = []
        for order in ORDERS[name]:
            samples = {s: sites[s].sample() for s in order}
            require(samples["A"]["visited"] == samples["B"]["visited"], "unequal work")
            pairs.append(dict(order=order, samples=samples))
        checks = sum(site.checks for site in sites.values())
        require(checks == 12, "incomplete short check")
    summary = {}
    for side in RULES:
        times = [pair["samples"][side]["ns"] for pair in pairs]
        summary[side] = dict(median_ms=statistics.median(times) / 1e6, slowest_ms=max(times) / 1e6)
    a, b = (summary[s]["median_ms"] for s in RULES)
    return dict(checks=checks, tools=tools, pairs=pairs, summary=summary,
                extra_compilations=sum(site.extra_compilations for site in sites.values()),
                preview_pool_creations=sum(site.pools for site in sites.values()),
                delta_ms=b - a, delta_percent=(b / a - 1) * 100, challenge_500ms=b <= 500)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="v0.5.0 release cargo-core")
    parser.add_argument("--candidate", type=Path, required=True, help="M5 cargo-core")
    args = parser.parse_args()
    binaries = {"A": args.baseline.resolve(strict=True), "B": args.candidate.resolve(strict=True)}
    hashes = {s: sha(cli) for s, cli in binaries.items()}
    require(hashes["A"] != hashes["B"], "same binary")
    versions = {s: subprocess.check_output([cli, "--version"], timeout=20, text=True).strip()
                for s, cli in binaries.items()}
    require(all(v.startswith("cargo-core 0.5.0 (rules v0.5 default,") for v in versions.values())
            and "v0.6" not in versions["A"] and "v0.6" in versions["B"], "release/candidate mismatch")
    manifest_sha = sha(MANIFEST)
    require(manifest_sha == "6b4743f9ba8aecdbd7c2bcc3bdd386fcc7b3fa5719c51ce08e43c55590016edc",
            "M0 manifest drift (use an LF checkout)")
    frozen = json.loads(MANIFEST.read_bytes())
    require(frozen["cases"].keys() == ORDERS.keys(), "fixture set drift")
    require(all(sha(ROOT / f) == h for f, h in frozen["sdk"].items()), "SDK drift")
    cases = {name: measure(name, frozen["cases"][name], binaries, hashes) for name in ORDERS}
    require(sha(MANIFEST) == manifest_sha and all(sha(cli) == hashes[s] for s, cli in binaries.items())
            and all(sha(ROOT / f) == h for f, h in frozen["sdk"].items()), "input or CLI drift")
    print(json.dumps(dict(scope="M5_edit_only", rules=RULES, cli_sha256=hashes, versions=versions,
                          inputs_sha256=manifest_sha, cases=cases, edit_pairs=4, formal_pairs=0,
                          warm_timing="not_run", checks=sum(c["checks"] for c in cases.values()),
                          extra_compilations=sum(c["extra_compilations"] for c in cases.values()),
                          preview_pool_creations=sum(c["preview_pool_creations"] for c in cases.values())),
                     sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
