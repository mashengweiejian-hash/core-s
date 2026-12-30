"""One native RC cost stage. No replay, trimming, network or fallback measurement."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = Path.cwd().resolve(strict=True)
sys.path.insert(0, str(ROOT / "scripts"))
import m2_bench as bench
from m2_measure import HOST, RULE, RELEASE, Site, output, preflight, require, sha, tools

LOCKS = {
    "docs/v1.0/GATES.md": "d94dfb146e6c5a3376f2487fea9ba3700cbcc9a39af1b990602aa0d85d103b74",
    "docs/v0.6/cost/frozen.json": "6b4743f9ba8aecdbd7c2bcc3bdd386fcc7b3fa5719c51ce08e43c55590016edc",
    "docs/v0.6/cost/concrete.rs": "a310be9b26ef4076772fc1ac931d94661aca165ffafcab1e8b3dd8031ad4f2fe",
    "scripts/v05/public.py": "1bf869eeea4f3b23422311071e6e0aac222750d7c98f03d64bbf8dbc54fe8a45",
    "scripts/m2_measure.py": "9904d471c7ca036e30bdb2d7c9bd10d2a82ded320f6c52031445b8a4ceb17a44",
    "scripts/m2_bench.py": "db47eb45bc9bf236b29d33be04fac729317c6070872dee064d8bda01df9d8393",
    "scripts/session_client.py": "1ed6f87379da370cf6ae1c2a445460cdcdd05a888329264fa78e4ac8f7fda590",
    "scripts/published.py": "152525128ac7587d049cc047539e240e5122c92253c45176fee86a9b5290355e",
    "scripts/cost_inputs.py": "e77a73ed3f4447ce057d9722d9b49be77f60c94b005fb02c54503dda1cc1be70"
}
WINDOWS = "x86_64-pc-windows-msvc"
DARWIN = "aarch64-apple-darwin"
WINDOWS_POLICY = {
    "min_b_faster": 30,
    "max_paired_delta_ns": {"reuse": -50_000_000, "published": -25_000_000},
    "required_calls": {"tools": 0, "cli": 0, "metadata": 2, "check": 1},
    "challenge_p50_ms": 500,
    "tail_gt_ms": 600,
    "quiet_host_p95_ms": {"starter": 850, "concrete": 600},
}
DARWIN_POLICY = dict(WINDOWS_POLICY, quiet_host_p95_ms={"starter": 660, "concrete": 570})
WINDOWS_POLICY = dict(WINDOWS_POLICY, core_p50_ms=100, quiet_host_p50_ms={"starter": 470, "concrete": 450})
SHARED = {WINDOWS: "windows_policy", DARWIN: "darwin_policy"}
LIMITS = {
    "x86_64-unknown-linux-gnu": {"starter": (140, 280), "concrete": (140, 430)},
    WINDOWS: {"starter": (600, None), "concrete": (600, None)},
    DARWIN: {"starter": (450, None), "concrete": (450, None)},
}
ARGS = ["core", "check", "--rules", "v0.8", "--schema", "core.agent.v2",
        "--json", "--stats", "--preview-stats"]
POSITION = {"stage": "cost", "phase": "identity"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def append(stream, row):
    stream.write(json.dumps(row, sort_keys=True, allow_nan=False) + "\n")
    stream.flush()


def bind():
    # Site also binds these paths in each isolated Cargo home. Never rely on PATH shims.
    for key in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER", "CORE_S_MEASURE", "CORE_S_REUSE",
                "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_TARGET", "CARGO_BUILD_RUSTC",
                "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        os.environ.pop(key, None)
    os.environ.update(CARGO_NET_OFFLINE="true", RUSTUP_TOOLCHAIN="stable")
    paths = tools()
    home = paths["rustc"].parents[3]
    sysroot = paths["rustc"].parents[1]
    require(sysroot.name == "stable-" + HOST and
            (sysroot / "lib/rustlib/multirust-channel-manifest.toml").is_file(),
            "direct stable host toolchain required")
    os.environ.update(RUSTUP_HOME=str(home), RUSTC=str(paths["rustc"]), CARGO=str(paths["cargo"]))
    require(tools() == paths, "toolchain selection changed")
    return paths


def identify(args, paths):
    require(__debug__ and sys.version_info >= (3, 12) and ROOT == bench.ROOT, "uncontrolled driver")
    require(RULE == "v0.8" and bench.CASES == ("starter", "concrete")
            and bench.GROUPS == {"reuse": ("off", "all"), "published": ("release", "all")},
            "unexpected arms")
    require({p: sha(ROOT / p) for p in LOCKS} == LOCKS, "frozen cost driver changed")
    require(tools() == paths, "direct tools changed")
    if sys.platform == "darwin":
        require(os.environ.get("MAC_DEV_QUEUE") == "1" and platform.machine() == "arm64",
                "native queue required")
    else:
        require(platform.machine().lower() in ("x86_64", "amd64"), "x86_64 required")
    binaries = dict(candidate=sha(args.candidate), release=sha(args.release))
    require(binaries["release"] == RELEASE and binaries["candidate"] != RELEASE
            and binaries["candidate"] == os.environ["CORE_RC_CLI_SHA256"],
            "incorrect CLI")
    probes = {name: digest(subprocess.check_output([paths[tool], *flags], timeout=30, stderr=subprocess.PIPE))
              for name, tool, flags in (("compiler", "rustc", ["-vV"]), ("cargo", "cargo", ["-Vv"]),
                                       ("cfg", "rustc", ["--print", "cfg", "--target", HOST]))}
    plan = dict(host=HOST, rules=RULE, frozen=bench.LOCK_SHA, binaries=binaries, probes=probes,
                tool_sha256={k: sha(v) for k, v in paths.items()},
                tool_versions={k: output(v, "-V").split()[1] for k, v in paths.items()},
                driver_sha256=sha(Path(__file__)), input_sha256=LOCKS,
                service_order={name: bench.orders(name, 40) for name in bench.CASES},
                cli_order={name: bench.orders(name, 9) for name in bench.CASES},
                groups=list(bench.GROUPS), arms=bench.GROUPS, limits_ms=LIMITS[HOST],
                cli_phases=["warm", "edit"], cli_args=ARGS, service_ablation=bench.MODES,
                cli_ablation=["off", "all"], samples_per_cell=40, smoke=False,
                service_phase_order=["initial", "warm", "edit", "restore"], delta="B-A",
                service_queue_to_notice="overlaps exclusive_ns", cli_pairs_per_cell=9)
    if HOST == WINDOWS:
        plan["windows_policy"] = WINDOWS_POLICY
    elif HOST == DARWIN:
        plan["darwin_policy"] = DARWIN_POLICY
    return plan


def windows_core(pairs):
    """Integer nanoseconds per hot B edit. Queue notification overlaps the wall clock."""
    non_cargo = ("tools", "cli", "revalidate", "worker_other", "worker_launch_ipc_exit", "outer")
    fields = {"cargo_check", "metadata", *non_cargo}
    values = []
    for number, pair in enumerate(pairs, 1):
        sample = pair["B"]
        wall = sample.get("ns")
        parts = sample.get("exclusive_ns")
        require(type(wall) is int and wall > 0 and type(parts) is dict and set(parts) == fields
                and all(type(v) is int and v >= 0 for v in parts.values()),
                f"Windows B pair {number} invalid exclusive timers")
        residual = wall - parts["cargo_check"] - parts["metadata"]
        require(residual == sum(parts[k] for k in non_cargo),
                f"Windows B pair {number} exclusive timers differ from wall")
        values.append(residual)
    ordered = sorted(values)
    return dict(n=len(values), values_ns=values, p50_ns=ordered[19], p95_ns=ordered[37],
                max_ns=ordered[-1], max_sample=values.index(ordered[-1]) + 1)


def shared_cell(cell, limits, policy, group):
    """One shared host group and fixture. Only the 40 paired hot edits enter the verdict."""
    pairs = cell["pairs"]
    require(len(pairs) == 40, "incomplete shared-host cell")
    extra = {}
    core_blocked = False
    if "core_p50_ms" in policy:
        core = extra["b_core"] = windows_core(pairs)
        core_blocked = core["p50_ns"] > policy["core_p50_ms"] * 1_000_000
    a = sorted(p["A"]["ns"] for p in pairs)
    b = sorted(p["B"]["ns"] for p in pairs)
    differences = [p["B"]["ns"] - p["A"]["ns"] for p in pairs]
    require([p["delta_ns"] for p in pairs] == differences, "paired difference mismatch")
    delta = sorted(differences)
    for key, ordered in (("A", a), ("B", b), ("delta", delta)):
        require([cell[key][k] for k in ("n", "p50_ns", "p95_ns", "max_ns")]
                == [40, ordered[19], ordered[37], ordered[39]], "shared-host quantile mismatch")
    faster = sum(d < 0 for d in differences)
    require(cell["b_faster"] == faster, "strict win count mismatch")
    calls_ok = sum(p["B"]["calls"] == policy["required_calls"] for p in pairs)
    no_extra_work = sum(all(p[s]["extra_checks"] == p[s]["pool_builds"] == 0 for s in "AB")
                        for p in pairs)
    blocked = (core_blocked or b[19] > limits[0] * 1_000_000 or faster < policy["min_b_faster"]
               or delta[19] > policy["max_paired_delta_ns"][group] or calls_ok != 40 or no_extra_work != 40)
    # Keep all outliers on both arms in measurement order. The unmodified published
    # CLI has only its original evidence, without synthetic internal stage timings.
    tails = [dict(pair=i, order=p["order"], side=s, delta_ns=p["delta_ns"], **p[s])
             for i, p in enumerate(pairs, 1) for s in p["order"]
             if p[s]["ns"] > policy["tail_gt_ms"] * 1_000_000]
    return dict(pairs=40, p50_ns=b[19], p95_ns=b[37], max_ns=b[39],
                a_p50_ns=a[19], a_p95_ns=a[37], a_max_ns=a[39],
                b_faster=faster, paired_delta_p50_ns=delta[19], calls_ok=calls_ok,
                no_extra_work=no_extra_work, over_600=tails,
                reduced_checks=cell["B"]["reduced_checks"], limits_ms=limits, blocked=blocked,
                challenge=b[19] <= policy["challenge_p50_ms"] * 1_000_000, **extra)


def service(dest, folder, inputs, binaries, paths, plan):
    """Invoke the frozen M2 primitives in their original order. Decide at every cell."""
    dest.mkdir(mode=0o700)
    bench.dump(dest / "plan.json", plan)
    summary = {"ablation": {}, "groups": {}}
    results = {}
    with (dest / "raw.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        exp = bench.Experiment(stream, inputs, binaries, paths)
        try:
            for name in bench.CASES:
                POSITION.update(phase="ablation", case=name)
                summary["ablation"][name] = exp.ablate(folder, name)
                require(all(exp.binding[k] == h for k, h in plan["probes"].items()), "probe mismatch")
            for group in bench.GROUPS:
                cells = summary["groups"][group] = {}
                metrics = results[group] = {}
                for name in bench.CASES:
                    POSITION.update(phase="service", case=name, group=group)
                    schedule = plan["service_order"][name]
                    cell = cells[name] = exp.pairs(folder, name, group, schedule)
                    pairs = cell["pairs"]
                    require(len(pairs) == 40 and [p["order"] for p in pairs] == schedule
                            and schedule.count("AB") == schedule.count("BA") == 20,
                            "service pairing incomplete")
                    if HOST in SHARED:
                        verdict = metrics[name] = shared_cell(cell, LIMITS[HOST][name], plan[SHARED[HOST]], group)
                        bench.dump(dest / f"{group}-{name}.json", dict(verdict=verdict, samples=cell))
                        detail = (f"{group} {name} B P50 {verdict['p50_ns']} ns "
                                  f"wins {verdict['b_faster']} paired delta {verdict['paired_delta_p50_ns']} ns "
                                  f"calls {verdict['calls_ok']} no extra work {verdict['no_extra_work']}")
                        if HOST == WINDOWS:
                            detail += (f" B_core P50 {verdict['b_core']['p50_ns']} ns"
                                       f" wall limit {LIMITS[HOST][name][0]} ms"
                                       f" core limit {WINDOWS_POLICY['core_p50_ms']} ms")
                        print(detail, "observed P95 ns A B", verdict["a_p95_ns"], verdict["p95_ns"],
                              "over 600 ms", len(verdict["over_600"]), flush=True)
                        require(not verdict["blocked"], detail)
                        continue
                    values = sorted(p["B"]["ns"] for p in pairs)
                    p50, p95 = values[19], values[37]
                    require([cell["B"][k] for k in ("p50_ns", "p95_ns", "max_ns")]
                            == [p50, p95, values[-1]], "quantile mismatch")
                    limits = LIMITS[HOST][name]
                    blocked = p50 > limits[0] * 1_000_000 or p95 > limits[1] * 1_000_000
                    verdict = metrics[name] = dict(pairs=40, p50_ns=p50, p95_ns=p95, max_ns=values[-1],
                        reduced_checks=cell["B"]["reduced_checks"], limits_ms=limits, blocked=blocked,
                        challenge=p50 < 1_000_000_000)
                    bench.dump(dest / f"{group}-{name}.json", dict(verdict=verdict, samples=cell))
                    print("B", group, name, "P50/P95 ns", p50, p95, "limit ms", *limits, flush=True)
                    require(not blocked, f"{group} {name} P50/P95 {p50}/{p95} ns exceeds {limits} ms")
            expected = 2 * (4 * (len(bench.MODES) + 2) + 1) + 8 * (2 + 2 * 40)
            require(exp.count == expected, "incomplete service checks")
        except BaseException:
            POSITION.update({k: exp.last[k] for k in ("case", "group", "pair", "side", "event", "mode")
                             if k in exp.last})
            if "phase" in exp.last:
                POSITION["last_event_phase"] = exp.last["phase"]
            raise
    bench.dump(dest / "summary.json", dict(**summary, status="COMPLETE", checks=exp.count,
               gates=results, raw_sha256=sha(dest / "raw.jsonl"), binding=exp.binding))
    return dict(checks=exp.count, pairs=160, gates=results), exp.binding


class CliSite(Site):
    """Independent warmed sites and a process clock for the v0.8 CLI control."""
    def __init__(self, base, name, side, inputs, binaries, paths, binding, stream):
        mode = "release" if side == "A" else "all"
        super().__init__(base, name, inputs, binaries, paths, mode, False, lambda *_a, **_k: None)
        self.binding, self.side, self.stream = binding, side, stream
        self.env.pop("CORE_S_MEASURE", None)
        self.env.pop("CORE_S_REUSE", None)
        self.measure("initial")
        self.measure("warm")

    def measure(self, phase, pair=None):
        POSITION.update(stage="cli", case=self.name, side=self.side, phase=phase, pair=pair)
        edited = phase == "edit"
        self.verify_inputs(edited)
        timed = pair is not None and phase in ("warm", "edit")
        argv = [self.env["CARGO"], *ARGS]
        row = dict(**POSITION, timed=timed)
        append(self.stream, dict(**row, event="attempt"))
        tick = time.perf_counter_ns()
        try:
            proc = subprocess.run(argv, cwd=self.app, env=self.env, capture_output=True, timeout=300)
        except subprocess.TimeoutExpired:
            append(self.stream, dict(**row, event="timeout", elapsed_ns=time.perf_counter_ns() - tick))
            raise
        elapsed = time.perf_counter_ns() - tick
        row.update(elapsed_ns=elapsed, exit=proc.returncode, stdout_sha256=digest(proc.stdout),
                   stderr_sha256=digest(proc.stderr))
        append(self.stream, dict(**row, event="exit"))
        require(proc.returncode == 0 and elapsed > 0, "CLI did not complete successfully")
        doc = json.loads(proc.stdout)
        root, visited = self.case["root"], sorted(self.case["visited"])
        require(doc["schema"] == "core.agent.v2" and doc["command"] == "check"
                and doc["rules"] == RULE and doc["status"] == "PASS" and not doc["diagnostics"]
                and doc["coverage"] == dict(roots=1, checked=len(visited), unknown=0), "CLI verdict")
        cache = doc.pop("cache")
        advice = {k: cache["advice"][k] for k in ("attempts", "cargo_checks", "adapter_builds")}
        require(cache["published"] is True and not cache.get("previews") and doc.pop("preview_cache") == []
                and all(v == 0 for v in advice.values()), "CLI preview work")
        if phase == "warm":
            require(cache["read"] == "same" and cache["reused"] == {root: "footprint"}
                    and not cache["executed"] and not cache["visited"] and not cache["invalidated"],
                    "CLI footprint hit missing")
        else:
            require(cache["executed"] == [root] and cache["visited"] == visited
                    and not cache["reused"], "CLI reanalysis missing")
            if phase == "initial":
                require(cache["read"] == "empty", "proof store not empty")
            else:
                require(cache["read"] == "changed" and set(cache["invalidated"]) == set(visited),
                        "CLI invalidation mismatch")
        snap = doc.pop("snapshot")
        require(self.identities.setdefault(edited, snap) == snap
                and len(set(self.identities.values())) == len(self.identities), "CLI generation changed")
        proof = self.inspect(snap)
        state, = (self.app / "target/core/v1").glob("*/state.json")
        data = state.read_bytes()
        ledger = json.loads(data)["payload"]["database"]["ledger"]["roots"][root]
        require(ledger["visited"] == visited and len(ledger.get("instances", {})) == proof["local_instances"],
                "proof scope changed")
        self.verify_inputs(edited)
        self.checks += 1
        row.update(snapshot=snap, visited=cache["visited"], executed=cache["executed"], read=cache["read"],
                   invalidated=cache["invalidated"], footprint_hit=bool(cache["reused"]), advice=advice,
                   proof_sha256=digest(data), proof_visited=ledger["visited"], **proof,
                   verdict_sha256=digest(json.dumps(doc, sort_keys=True).encode()))
        append(self.stream, dict(**row, event="check"))
        return row

    def next_pair(self, phase, n):
        if phase == "warm":
            return self.measure(phase, n)
        self.source.write_bytes(self.changed)
        try:
            edit = self.measure("edit", n)
        finally:
            self.source.write_bytes(self.clean)
        self.measure("restore", n)
        return edit


def cli_cost(dest, folder, inputs, binaries, paths, plan, binding):
    POSITION.clear()
    POSITION.update(stage="cli", phase="setup")
    dest.mkdir(mode=0o700)
    bench.dump(dest / "schedule.json", plan)
    result = {}
    with (dest / "samples.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for name in bench.CASES:
            with tempfile.TemporaryDirectory(dir=folder) as d:
                sites = {s: CliSite(Path(d) / s, name, s, inputs, binaries, paths, binding, stream)
                         for s in "AB"}
                case = result[name] = {}
                for phase in plan["cli_phases"]:
                    series = []
                    for n, order in enumerate(plan["cli_order"][name], 1):
                        rows = {s: sites[s].next_pair(phase, n) for s in order}
                        bench.compare(rows["A"], rows["B"])
                        series.append(dict(pair=n, order=order, samples=rows))
                    require(len(series) == 9, "incomplete CLI cell")
                    stats = {k: bench.quantiles([p["samples"][k]["elapsed_ns"] for p in series])
                             for k in "AB"}
                    a, b = (stats[k]["p50_ns"] for k in "AB")
                    blocked = phase == "warm" and (b - a) * 5 > a and b - a > 100_000_000
                    POSITION.update(phase=phase, pair=9)
                    verdict = case[phase] = dict(stats=stats, delta_ns=b-a, blocked=blocked)
                    bench.dump(dest / f"{name}-{phase}.json", dict(verdict=verdict, pairs=series))
                    print("CLI", name, phase, "A/B median ns", a, b, flush=True)
                    require(not blocked, f"{name} warm regression {a} to {b} ns")
                require(all(s.checks == 29 and s.binding == binding for s in sites.values()),
                        "CLI count or tool binding")
    checks = [x for line in (dest / "samples.jsonl").read_bytes().splitlines()
              if (x := json.loads(line))["event"] == "check"]
    expected = [(name, phase, n, s) for name in bench.CASES for phase in plan["cli_phases"]
                for n, order in enumerate(plan["cli_order"][name], 1) for s in order]
    actual = [(x["case"], x["phase"], x["pair"], x["side"]) for x in checks if x["timed"]]
    require(len(checks) == 116 and actual == expected and len(actual) == 72, "CLI sequence mismatch")
    summary = dict(cases=result, formal_pairs=36, measured_checks=72, checks=116, extra_compilations=0,
                   pool_builds=0, samples_sha256=sha(dest / "samples.jsonl"))
    bench.dump(dest / "result.json", summary)
    return summary


def run(args):
    paths, inputs = bind(), preflight()
    plan = identify(args, paths)
    bench.dump(args.out / "plan.json", plan)
    with tempfile.TemporaryDirectory(prefix="c7-") as d:
        folder = Path(d).resolve(strict=True)
        if sys.platform == "darwin":
            require(folder.stat().st_dev == ROOT.stat().st_dev, "temporary volume mismatch")
        binaries = bench.pin(folder, args)
        require({k: h for k, (_, h) in binaries.items()} == plan["binaries"], "pin mismatch")
        stats, binding = service(args.out / "service", folder, inputs, binaries, paths, plan)
        require(identify(args, paths) == plan and preflight() == inputs, "post-service identity changed")
        cli = cli_cost(args.out / "cli", folder, inputs, binaries, paths, plan, binding)
        require(all(h == sha(p) for p, h in binaries.values()), "temporary binary changed")
        require(identify(args, paths) == plan and preflight() == inputs, "final identity changed")
    bench.dump(args.out / "result.json", dict(status="PASS", host=HOST, rules=RULE, service=stats,
               cli=cli, binaries=plan["binaries"], plan_sha256=sha(args.out / "plan.json")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", dest="candidate", type=Path, required=True)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(mode=0o700)
    try:
        run(args)
    except Exception as exc:
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)
                  if Path(f.filename).name in ("run.py", "m2_measure.py", "m2_bench.py", "session_client.py")]
        reason = type(exc).__name__
        if type(exc) is ValueError and traceback.extract_tb(exc.__traceback__)[-1].name == "require":
            # Fixed assertion text only. Never forward subprocess errors or a local path.
            reason = str(exc)
        issue = dict(status="HOLD", error=type(exc).__name__, at=POSITION, detail=reason, frames=frames)
        bench.dump(args.out / "HOLD.json", issue)
        print("cost HOLD", json.dumps(issue, sort_keys=True), flush=True)
        raise SystemExit(1) from None
