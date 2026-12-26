"""Single-host G5 RC timing. Run from the frozen repository in a new output folder."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path.cwd().resolve(strict=True)
FROZEN = {
    "docs/v0.6/GATES.md": "d4a2de6d5552689ca6c45bdffb5483a1c44271f05e8cc897d9cb20cd3ce06c0c",
    "docs/v0.6/cost/frozen.json": "6b4743f9ba8aecdbd7c2bcc3bdd386fcc7b3fa5719c51ce08e43c55590016edc",
    "docs/v0.6/cost/check.py": "5eaade41407d3e5c5f0b8c4015ca5f29ff73b5c733fe856dc2710823cdda973f",
    "docs/v0.6/cost/short.py": "2a602cb12d2bca7b599e9bf99c9739d18dc60ebdd5c8e54105a1e63956a9be43",
    "docs/v0.6/cost/README.md": "3bc7f04c3ef7830de2b93e6e34a4ce6eaad973ca5fec3993a4b3d007faa1a223",
    "scripts/v05/public.py": "b3c567e8e6a751565dff547f063c79a3ba9d4f862cb75cf01a13ae9f4091abaa",
}
# Digests of the executable inside each published v0.5.0 archive.
BASELINES = {
    "aarch64-apple-darwin": "fc4c81b7bb562e83f93a87f38117de5e3250d080f8509fc13f4bf713783271f9",
    "x86_64-unknown-linux-gnu": "c348e79ec5e4707683d49c386f10df8a850f49fe42e27ac84c65d5d1f2ad5b12",
    "x86_64-pc-windows-msvc": "67cce39f65e8c1e980b0a8d74622a3e83b2b32097c9391a51f74c49fb362bfd4",
}
HOSTS = {
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("Windows", "amd64"): "x86_64-pc-windows-msvc",
}
CLI = ["cargo", "core", "check", "--rules", None, "--schema", "core.agent.v2",
       "--json", "--stats", "--preview-stats"]
NAMES = ("starter", "concrete")
PHASES = ("warm", "edit")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def lock():
    if {f: digest((ROOT / f).read_bytes()) for f in FROZEN} != FROZEN:
        raise ValueError("cost source or input lock changed")


lock()
sys.path.insert(0, str(ROOT / "docs/v0.6/cost"))
from short import MANIFEST, RULES, Site, inputs, require, sha


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")


def schedule():
    return [{"case": name, "phase": phase, "pair": i + 1,
             "order": "AB" if (index + i) % 2 == 0 else "BA"}
            for index, name in enumerate(NAMES) for phase in PHASES for i in range(9)]


def command(side):
    args = CLI.copy()
    args[4] = RULES[side]
    return args


def identify(binaries, expected):
    lock()
    require(__debug__ and sys.version_info >= (3, 12), "Python 3.12+ with assertions required")
    require(RULES == {"A": "v0.5", "B": "v0.6"}, "rules changed")
    require(not binaries["A"].samefile(binaries["B"]) and expected["A"] != expected["B"], "shared CLI")
    require({s: sha(p) for s, p in binaries.items()} == expected, "G0 CLI mismatch")
    host = HOSTS[platform.system(), platform.machine().lower()]
    require(BASELINES[host] == expected["A"], "baseline does not match release executable")
    versions = {s: subprocess.check_output([p, "--version"], timeout=20, text=True).strip()
                for s, p in binaries.items()}
    require(all(v.startswith("cargo-core 0.5.0 (rules v0.5 default,") for v in versions.values())
            and "v0.6" not in versions["A"] and "v0.6" in versions["B"], "version mismatch")
    versions["rustc"] = subprocess.check_output(["rustc", "-vV"], timeout=20).decode()
    versions["cargo"] = subprocess.check_output(["cargo", "-Vv"], timeout=20).decode()
    require("host: " + host in versions["rustc"].splitlines(), "non-native compiler")
    require("host: " + host in versions["cargo"].splitlines(), "non-native cargo")
    frozen = json.loads(MANIFEST.read_bytes())
    require(frozen["baseline"] == "a5d31f2365063c7c4d09ffec4819b309d82f8717", "release ref")
    require(set(frozen["cases"]) == set(NAMES), "fixture set drift")
    require(all(sha(ROOT / f) == h for f, h in frozen["sdk"].items()), "SDK drift")
    for name, case in frozen["cases"].items():
        require({k: digest(v) for k, v in inputs(name).items()} == case["files"], "fixture drift")
    return dict(host=host, versions=versions, cli_sha256=expected, rules=RULES, frozen=frozen,
                source_sha256=FROZEN, commands={s: command(s) for s in RULES},
                driver_sha256=sha(Path(__file__)), order=schedule())


class MeasuredSite(Site):
    """Use the frozen setup and proof inspection. Clock only the child command."""

    def __init__(self, base, name, side, cli, identity, out):
        self.out, self.name, self.identity = out, name, identity
        case = identity["frozen"]["cases"][name]
        super().__init__(base, name, case, side, cli, identity["cli_sha256"][side])

    def check(self, phase, pair=None):
        timed = pair is not None and phase in PHASES
        edited = phase == "edit"
        expected = self.case["files"].copy()
        if edited:
            expected["src/lib.rs"] = self.case["edited_sha256"]
        require(all(sha(self.app / key) == value for key, value in expected.items()), "input drift")
        args = command(self.side)
        stem = self.name + "-" + self.side + "-" + str(self.checks + 1).zfill(2)
        raw = self.out / "raw" / stem
        start = now()
        # Preserve the same timeout and child-process boundary as short.py.
        tick = time.perf_counter_ns()
        try:
            p = subprocess.run(args, cwd=self.app, env=self.env, capture_output=True, timeout=300)
        except subprocess.TimeoutExpired as err:
            elapsed = time.perf_counter_ns() - tick
            raw.with_suffix(".stdout").write_bytes(err.stdout or b"")
            raw.with_suffix(".stderr").write_bytes(err.stderr or b"")
            save(raw.with_suffix(".json"), dict(phase=phase, pair=pair, timed=timed,
                 start=start, elapsed_ns=elapsed, timeout=True))
            raise
        elapsed = time.perf_counter_ns() - tick
        row = dict(case=self.name, side=self.side, phase=phase, pair=pair, timed=timed, raw=stem,
                   start=start, elapsed_ns=elapsed, returncode=p.returncode,
                   stdout_sha256=digest(p.stdout), stderr_sha256=digest(p.stderr))
        raw.with_suffix(".stdout").write_bytes(p.stdout)
        raw.with_suffix(".stderr").write_bytes(p.stderr)
        save(raw.with_suffix(".json"), row)
        require(p.returncode == 0 and elapsed > 0, stem + " check failed")
        doc = json.loads(p.stdout)
        root, visited = self.case["root"], sorted(self.case["visited"])
        require(doc["schema"] == "core.agent.v2" and doc["command"] == "check"
                and doc.get("rules") == (RULES[self.side] if self.side == "B" else None)
                and doc["status"] == "PASS"
                and doc["coverage"] == {"roots": 1, "checked": len(visited), "unknown": 0},
                "strict verdict")
        stats = doc["cache"]
        advice = {k: stats["advice"][k] for k in ("attempts", "cargo_checks", "adapter_builds")}
        require(stats["published"] is True and not stats.get("previews") and doc["preview_cache"] == []
                and all(value == 0 for value in advice.values()), "preview work on PASS")
        self.extra_compilations += advice["cargo_checks"] + advice["adapter_builds"]
        self.pools += any((self.base / "owner" / path).exists()
                          for path in (".core-s-pins-v1", ".core-s-material-v1"))
        require(not self.pools, "preview pool created")
        snap = doc["snapshot"]
        if phase == "warm":
            require(stats["read"] == "same" and stats["reused"] == {root: "footprint"}
                    and not stats["executed"] and not stats["invalidated"] and not stats["visited"],
                    "no direct footprint hit")
        else:
            require(stats["executed"] == [root] and stats["visited"] == visited
                    and not stats["reused"], "missing reanalysis")
            if phase == "initial":
                require(stats["read"] == "empty", "proof store not empty")
            else:
                require(stats["read"] == "changed" and set(stats["invalidated"]) == set(visited),
                        "wrong invalidation scope")
        if edited:
            require(snap != self.original and self.edited in (None, snap), "edit not stable")
            self.edited = snap
        elif phase != "initial":
            require(snap == self.original, "original snapshot drift")
        state, = (self.base / "target/core/v1").glob("*/state.json")
        data = state.read_bytes()
        proof = json.loads(data)["payload"]["database"]["ledger"]["roots"][root]
        raw.with_suffix(".proof.json").write_bytes(data)
        instances = self.inspect(doc)
        require(self.tools["host"] == self.identity["host"], "non-native target")
        require(self.tools["compiler"] == digest(self.identity["versions"]["rustc"].encode())
                and self.tools["cargo"] == digest(self.identity["versions"]["cargo"].encode()),
                "tool version drift")
        require(proof["visited"] == visited and instances == len(proof.get("instances", {})) == 0,
                "unexpected proof footprint or local generic instance")
        require(all(sha(self.app / key) == value for key, value in expected.items()), "input modified")
        self.checks += 1
        row.update(snapshot=snap, proof_sha256=digest(data), local_instances=instances,
                   executed=stats["executed"], visited=stats["visited"], proof_visited=proof["visited"],
                   invalidated=stats["invalidated"], reused=stats["reused"], advice=advice,
                   preview_rows=len(doc["preview_cache"]), preview_pool_creations=self.pools)
        with (self.out / "samples.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
        return row

    def sample(self, phase, number):
        if phase == "warm":
            return self.check("warm", number)
        self.source.write_bytes(self.changed)
        result = self.check("edit", number)
        self.source.write_bytes(self.clean)
        self.check("restore", number)
        return result


def summarize(phase, pairs):
    require(len(pairs) == 9, "incomplete sequence")
    times = {}
    for side in RULES:
        rows = [p["samples"][side] for p in pairs]
        values = [row["elapsed_ns"] for row in rows]
        slow = max(rows, key=lambda r: r["elapsed_ns"])
        times[side] = dict(median_ns=statistics.median(values), slowest_ns=slow["elapsed_ns"],
                           slowest_pair=slow["pair"], observations_ns=values)
    a, b = (times[s]["median_ns"] for s in RULES)
    delta = b - a
    # Strict conjunction on integer nanoseconds. An equality is not a blocker.
    blocked = phase == "warm" and delta * 5 > a and delta > 100_000_000
    return dict(summary=times, delta_ns=delta, delta_percent=100.0 * delta / a, blocked=blocked,
                challenge_500ms=b <= 500_000_000 if phase == "edit" else None, pairs=pairs)


def run(out, binaries, expected):
    identity = identify(binaries, expected)
    save(out / "schedule.json", identity)
    result = dict(schema="core.rc.cost.v06", started=now(), host=identity["host"], cli_sha256=expected,
                  rules=RULES, schedule_sha256=sha(out / "schedule.json"), cases={})
    common = None
    for name in NAMES:
        with tempfile.TemporaryDirectory(prefix="g5-") as folder:
            temp = Path(folder).resolve(strict=True)
            sites = {s: MeasuredSite(temp / s, name, s, binaries[s], identity, out) for s in RULES}
            case = result["cases"][name] = {"tools": {s: site.tools for s, site in sites.items()}}
            for site in sites.values():
                platform_key = {k: site.tools[k] for k in ("host", "compiler", "cargo", "cfg", "flags")}
                if common is None:
                    common = platform_key
                require(common == platform_key, "different toolchain, configuration or host")
            for phase in PHASES:
                pairs = []
                for spec in identity["order"]:
                    if spec["case"] != name or spec["phase"] != phase:
                        continue
                    samples = {s: sites[s].sample(phase, spec["pair"]) for s in spec["order"]}
                    for k in ("visited", "proof_visited", "executed", "reused", "local_instances"):
                        require(samples["A"][k] == samples["B"][k], "unequal measured work")
                    pairs.append(dict(order=spec["order"], pair=spec["pair"], samples=samples))
                case[phase] = summarize(phase, pairs)
                save(out / (name + "-" + phase + ".json"), case[phase])
                print(name, phase, case[phase]["summary"], flush=True)
                require(not case[phase]["blocked"], name + " warm regression")
            require(all(site.checks == 29 and not site.extra_compilations and not site.pools
                        for site in sites.values()), "check count or preview drift")
    require(identify(binaries, expected) == identity, "frozen inputs changed")
    rows = [json.loads(line) for line in (out / "samples.jsonl").read_bytes().splitlines()]
    measured = [(r["case"], r["phase"], r["pair"], r["side"]) for r in rows if r["timed"]]
    order = [(s["case"], s["phase"], s["pair"], v) for s in schedule() for v in s["order"]]
    require(measured == order and len(measured) == 72 and len(rows) == 116, "incomplete order")
    result.update(status="PASS", finished=now(), formal_pairs=36, warm_pairs=18, edit_pairs=18,
                  measured_checks=72, checks=len(rows), extra_compilations=0, preview_pool_creations=0,
                  samples_sha256=sha(out / "samples.jsonl"))
    save(out / "result.json", result)
    print("G5 cost PASS 36 pairs, 72 timed checks, 116 total, no preview builds or pools", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate"):
        p.add_argument("--" + name, type=Path, required=True)
        p.add_argument("--" + name + "-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    opts = p.parse_args()
    out = opts.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "raw").mkdir()
    try:
        run(out, {"A": opts.baseline.resolve(strict=True), "B": opts.candidate.resolve(strict=True)},
            {"A": opts.baseline_sha256, "B": opts.candidate_sha256})
    except BaseException as error:
        save(out / "HOLD.json", dict(status="HOLD", at=now(), reason=type(error).__name__))
        raise


if __name__ == "__main__":
    main()
