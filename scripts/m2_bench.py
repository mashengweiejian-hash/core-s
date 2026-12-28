"""Public G2 paired experiment. A sample failure ends the experiment, without replacement."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from time import perf_counter_ns as now

from m2_measure import (EXE, HOST, LOCK_SHA, OFF, RELEASE, ROOT, Site, output,
                        preflight, require, sha, tools)

# Freeze all treatment choices before opening a service or checking a project.
CASES = ("starter", "concrete")
GROUPS = {"reuse": ("off", "all"), "published": ("release", "all")}
MODES = ("off", "tools", "cli", "metadata") + (("native",) if os.name == "nt" else ()) + ("all",)
WORK = ("status", "verdict_sha256", "executed", "visited", "invalidated", "local_instances", "extra_checks",
        "pool_builds", "read", "footprint_hit")


def dump(path, body):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(body, f, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


def pin(folder, args):
    result = {}
    for role in ("candidate", "release"):
        source = getattr(args, role).resolve(strict=True)
        dest = folder / role / EXE
        dest.parent.mkdir()
        shutil.copy2(source, dest)
        dest.chmod(0o500)
        h = sha(dest)
        require(h == sha(source) and (h == RELEASE) == (role == "release"), "binary mismatch")
        version = "0.6.0" if role == "release" else "0.8.0"
        default = "v0.6" if role == "release" else "v0.8"
        require(output(dest, "--version").startswith(f"cargo-core {version} (rules {default} default,"), "CLI version")
        result[role] = dest, h
    return result


def orders(name, count):
    return [("AB", "BA")[(i + CASES.index(name)) % 2] for i in range(count)]


def quantiles(values):
    n = len(values)
    ordered = sorted(values)
    return dict(n=n, p50_ns=ordered[(n * 50 - 1) // 100], p95_ns=ordered[(n * 95 - 1) // 100],
                max_ns=max(values), max_sample=values.index(max(values)) + 1)


def compare(a, b):
    require(all(a[key] == b[key] for key in WORK), "unequal workloads")


def reductions(measured):
    require(measured["off"]["calls"] == OFF, "full-path count")
    for key in ("tools", "cli", "metadata"):
        for mode in (key, "all"):
            require(measured[mode]["calls"][key] < OFF[key], "no service reduction " + key)
    for mode in set(MODES) - {"all"}:
        for key in OFF:
            if key != mode:
                require(measured[mode]["calls"][key] == OFF[key], "confounded service reduction")


class Experiment:
    def __init__(self, stream, inputs, binaries, paths):
        self.stream = stream
        self.inputs = inputs
        self.binaries = binaries
        self.paths = paths
        self.context = {}
        self.binding = None
        self.count = 0
        self.last = {}
        self.started = now()

    def record(self, event, **values):
        self.started = now()
        self.last = dict(**self.context, event=event, **values)
        self.stream.write(json.dumps(self.last, sort_keys=True, allow_nan=False) + "\n")
        self.stream.flush()
        self.count += event == "check"

    def site(self, folder, name, side, mode, service):
        def record(event, **values):
            self.record(event, side=side, mode=mode, service=service, **values)
        return Site(folder, name, self.inputs, self.binaries, self.paths, mode, service, record)

    def warmup(self, site):
        first = site.check("initial")
        warm = site.check("warm")
        if self.binding is None:
            self.binding = site.binding
        require(self.binding == site.binding, "toolchain or build configuration differs across sides")
        return dict(initial=first["ns"], unchanged=warm["ns"])

    def ablate(self, folder, name):
        results = {}
        for service in (True, False):
            kind = "service" if service else "cli"
            self.context = dict(case=name, group="ablation", pair=0)
            rows = {}
            for mode in MODES if service else ("off", "all"):
                with tempfile.TemporaryDirectory(dir=folder) as d:
                    with self.site(Path(d) / "x", name, kind, mode, service) as site:
                        self.warmup(site)
                        rows[mode] = site.sample()
                        compare(rows["off"], rows[mode])
                        if service and mode == "all":
                            # Cancel an authorized current view. Active-child
                            # termination and reaping have separate G1 barriers.
                            site.invalidate("cancel")
                            site.check("warm")
                            site.invalidate("close")
            if service:
                reductions(rows)
            require(rows["off"]["calls"] == OFF, "off mode mismatch")
            require(rows["all"]["calls"]["metadata"] < OFF["metadata"], "redundant metadata")
            results[kind] = rows
        return results

    def pairs(self, folder, name, group, schedule):
        self.context = dict(case=name, group=group, pair=0)
        with tempfile.TemporaryDirectory(dir=folder) as d, ExitStack() as stack:
            sites, warm, samples = {}, {}, []
            for side, mode in zip("AB", GROUPS[group]):
                sites[side] = stack.enter_context(self.site(Path(d) / side, name, side, mode, mode != "release"))
                warm[side] = self.warmup(sites[side])
            for n, order in enumerate(schedule, start=1):
                self.context.update(order=order, pair=n)
                rows = {key: sites[key].sample() for key in order}
                a, b = rows["A"], rows["B"]
                compare(a, b)
                if group == "reuse":
                    require(a["calls"] == OFF, "disabled path")
                delta = b["ns"] - a["ns"]
                samples.append(dict(order=order, A=a, B=b, delta_ns=delta))
                self.record("pair", delta_ns=delta)
                if n % 5 == 0 or n == len(schedule):
                    print(name, group, n, "/", len(schedule), flush=True)
        result = dict(pairs=samples, warmup_ns=warm)
        for side in "AB":
            rows = [p[side] for p in samples]
            result[side] = quantiles([row["ns"] for row in rows])
            if "calls" in rows[0]:
                result[side]["reduced_checks"] = {
                    key: sum(row["calls"][key] < OFF[key] for row in rows)
                    for key in ("tools", "metadata", "cli")}
                if side == "B":
                    require(min(result[side]["reduced_checks"].values()) > 0, "no reduction")
        result["delta"] = quantiles([p["delta_ns"] for p in samples])
        result["b_faster"] = sum(p["delta_ns"] < 0 for p in samples)
        return result


def run(args):
    pins = preflight()
    paths = tools()
    if sys.platform == "darwin":
        require(os.environ.get("MAC_DEV_QUEUE") == "1", "mac-dev required")
    with tempfile.TemporaryDirectory(prefix="m2-") as tmp:
        folder = Path(tmp).resolve(strict=True)
        if sys.platform == "darwin":
            require(folder.stat().st_dev == ROOT.stat().st_dev, "physical temp volume")
        binaries = pin(folder, args)
        count = 1 if args.smoke else 40
        schedule = {k: orders(k, count) for k in CASES}
        identity = dict(host=HOST, rules="v0.6", frozen=LOCK_SHA, smoke=args.smoke,
                        binaries={k: sha(v[0]) for k, v in binaries.items()},
                        tool_sha256={k: sha(v) for k, v in paths.items()},
                        tool_versions={k: output(v, "-V").split()[1] for k, v in paths.items()},
                        scripts={k: sha(ROOT / "scripts" / k) for k in
                                 ("m2_measure.py", "m2_bench.py", "session_client.py")},
                        git=output("git", "-C", ROOT, "rev-parse", "HEAD"))
        plan = dict(**identity, cases=CASES, group_order=list(GROUPS), arms=GROUPS, schedule=schedule,
                    service_ablation=MODES, cli_ablation=["off", "all"], samples_per_cell=count,
                    phase_order=["initial", "warm", "edit", "restore"], delta="B-A",
                    cancel="revoke current group", close="withdraw trust",
                    direct_probes_and_check="Cargo metadata + tool probes + Cargo check, excludes worker and grandchildren",
                    release="unmodified executable, no internal counters",
                    queue_to_notice_ns="overlapping observation at client, excluded from exclusive_ns")
        dump(args.out / "plan.json", plan)
        with (args.out / "raw.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
            experiment = Experiment(stream, pins, binaries, paths)
            try:
                ablation = {name: experiment.ablate(folder, name) for name in CASES}
                data = {group: {name: experiment.pairs(folder, name, group, schedule[name])
                                for name in CASES} for group in GROUPS}
                require(all(h == sha(path) == sha(getattr(args, k))
                            for k, (path, h) in binaries.items()), "binary changed")
                require(identity["tool_sha256"] == {k: sha(v) for k, v in tools().items()}, "tools changed")
                require(preflight() == pins, "input changed")
                require(experiment.count == 2 * (4 * (len(MODES) + 2) + 1) + 8 * (2 + 2 * count),
                        "check count")
            except BaseException as exc:
                # Keep all earlier observations and the failed cell, no retries.
                record = {k: v for k, v in experiment.last.items()
                          if k in ("event", "phase", "case", "group", "pair", "side", "mode", "service")}
                dump(args.out / "failure.json", dict(last=record, error=type(exc).__name__,
                                                     since_last_event_ns=now() - experiment.started, status="HOLD"))
                raise
        dump(args.out / "summary.json", dict(**identity, groups=data, ablation=ablation,
                                              checks=experiment.count, status="SMOKE" if args.smoke else "COMPLETE"))
        print("smoke" if args.smoke else "calibration", HOST, experiment.count, "verified checks", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    require(not any(args.out.iterdir()), "nonempty measurement directory")
    try:
        run(args)
    except Exception as error:
        # The code location identifies the assertion even for failures before
        # the first check. Never echo paths, process output or environment.
        tb = error.__traceback__
        frames = []
        while tb:
            if Path(tb.tb_frame.f_code.co_filename).name in ("m2_bench.py", "m2_measure.py"):
                frames.append(tb.tb_lineno)
            tb = tb.tb_next
        print("M2 HOLD", type(error).__name__, frames, flush=True)
        raise SystemExit(1) from None
