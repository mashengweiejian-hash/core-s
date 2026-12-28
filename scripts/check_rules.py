"""Real proof-cache and stale-query isolation, including non-default versions."""
from itertools import permutations
from pathlib import Path
import tempfile
import json
import runpy
import subprocess
import sys
from e2e import ROOT, Trial, require
from v04.mixed.lab import encode, sha, snapshot

MODERN = ("v0.4", "v0.5", "v0.6")
VERSIONS = ("v0.1", "v0.2", "v0.3", *MODERN)
ENTRY = "#[core_contracts::entry(use_units)]\n"


def counterexamples(t, parent):
    """One protocol-1 recording per rule, under the same source and tests."""
    adapter = t.work / "tests/core_verify.rs"
    original = adapter.read_bytes()
    # v0.1 predates #[entry]. Use the same direct function binding for all
    # six trials; restore the original SDK-bound control below.
    direct = original.replace(b"__CORE_ENTRY_use_units as SPEND", b"spend")
    direct = direct.replace(b"(SPEND.2)", b"spend").replace(b"SPEND.1", b'"meter::spend"')
    require(direct != original and b"SPEND" not in direct, "entry fixture drift")
    adapter.write_bytes(direct)
    fault = t.faults()[3]
    t.src.write_bytes(fault.replace(ENTRY, "").encode())
    identities = set()
    store = parent / "target/core/v1"

    def denied(case, rule, reason):
        doc = t.core("replay", case, "--rules", rule, rc=2)
        require(doc["l1"]["status"] == "PASS" and doc["status"] == doc["l2"]["status"] == "UNKNOWN"
                and doc["l2"]["reason"] == reason and "attempts" not in doc["l2"], (rule, reason))

    for rule in VERSIONS:
        failure = t.core("verify", t.symbol, "--rules", rule, "--seed", "7", rc=1)
        record = failure["l2"]["counterexample"]
        case = failure["l2"]["ce_id"]
        [saved] = store.glob("*/counterexamples/" + case + ".json")
        data = saved.read_bytes()
        require(failure["status"] == "COUNTEREXAMPLE" and json.loads(data) == record
                and case == "ce_" + sha(data) and record["snapshot"] == failure["snapshot"], rule)
        identities.add(record["identity"])
        same = t.core("replay", case, "--rules", rule, rc=1)["l2"]
        require(same["reproduced"] and same["ce_id"] == case and same["attempts"] == 1
                and same["origin_snapshot"] == record["snapshot"]
                and same["sequence"] == record["minimal"]["sequence"]
                and same["original_root"] == record["minimal"]["failure"]["root"], rule)
        for other in VERSIONS:
            if rule != other:
                denied(case, other, "REPLAY_BINDING_CHANGED")
        # Reject a changed identity even when the record is correctly re-addressed.
        edit = encode(dict(record, identity=sha(record["identity"].encode())))
        new_id = "ce_" + sha(edit)
        require(new_id != case, "tamper control")
        try:
            saved.write_bytes(edit)
            denied(case, rule, "INVALID_RECORD")
        finally:
            saved.write_bytes(data)
        with saved.with_name(new_id + ".json").open("xb") as output:
            output.write(edit)
        denied(new_id, rule, "REPLAY_BINDING_CHANGED")
    require(len(identities) == len(VERSIONS), "L2 identity collision")
    print("L2: 6 same-rule reproductions, 30 cross-rule and 12 tamper refusals passed", flush=True)

    adapter.write_bytes(original)
    t.src.write_bytes(fault.encode())
    for old in MODERN:
        failure = t.core("verify", t.symbol, "--rules", old, "--seed", "7", rc=1)
        require(failure["status"] == "COUNTEREXAMPLE", "control counterexample")
        case = failure["l2"]["ce_id"]
        require(t.core("replay", case, "--rules", old, rc=1)["l2"]["reproduced"], "same-rule replay")
        for new in MODERN:
            if old != new:
                denied(case, new, "REPLAY_BINDING_CHANGED")
    print("SDK-bound control: 3 same-rule reproductions and 6 cross-rule refusals passed", flush=True)


def public_receipts(t, parent, checks):
    """v3 opt-in is per invocation. Never project an old or mislabeled reply."""
    broker = ROOT / "skills/core-rust/scripts/agent.py"
    policy = parent / "public.json"
    policy.write_bytes(encode(dict(symbols=[t.symbol], bindings=[], paths=[], terminals=[],
                                   numeric_actions=False, boundaries=[])))
    env = dict(t.env, CORE_AGENT_SCHEMA="core.agent.v3", CORE_PUBLIC_POLICY=str(policy))
    receipt = runpy.run_path(str(broker))["receipt"]
    for requested, wire in ((None, checks["v0.6"]), ("v0.6", checks["v0.5"]),
                            ("v0.6", dict(checks["v0.6"], rules="v0.5"))):
        try:
            receipt(subprocess.CompletedProcess([], 0, encode(wire)), ["check"], "core.agent.v3", requested)
        except (KeyError, ValueError):
            continue
        raise AssertionError("cross-rule v3 receipt accepted")
    for args in (["check"], ["query", t.symbol], ["impact", t.symbol]):
        out = subprocess.check_output([sys.executable, "-I", "-B", broker, *args, "--rules", "v0.6"],
                                      env=env, cwd=t.work, timeout=300)
        doc = json.loads(out)
        require(doc["schema"] == "core.public.v3" and doc["rules"] == "v0.6"
                and doc["command"] == args[0] and b"snapshot" not in out, "v3 projection")
    print("v3: explicit selection and mismatched receipt refusals passed", flush=True)


def check(parent):
    t = Trial(parent, "starter")
    # A symlinked registry is not an admissible v3 source. Use the same
    # byte-exact, locked crate extraction as the public SDK pilot. No policy grants.
    snapshot(parent, ROOT / "examples/invoice-import")
    home = parent / "cargo-home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "sdk"\n[source.sdk]\ndirectory = '
        + json.dumps((parent / "sources").as_posix()) + "\n", encoding="utf-8")
    t.env["CARGO_HOME"] = str(home)
    require(t.original.count(ENTRY) == 1, "entry fixture")
    t.src.write_bytes(t.original.replace(ENTRY, "").encode())
    snapshots = {}
    for rules in VERSIONS:
        doc = t.core("check", "--rules", rules, "--stats")
        require(doc["status"] == "PASS" and doc["cache"]["published"], "missing proof")
        require(not doc["cache"]["reused"], "cross-version hit")
        snapshots[rules] = doc["snapshot"]
    require(len(set(snapshots.values())) == len(VERSIONS), "snapshot collision")
    views = {}
    for rules in MODERN:
        view = t.core("check", "--rules", rules, "--schema", "core.agent.v3", "--preview-cache", "off")
        require(view["schema"] == "core.agent.v3" and view["status"] == "PASS"
                and view["snapshot"] != snapshots[rules], "v3 selection isolation")
        if rules == "v0.6":
            require(view["rules"] == rules, "explicit rules echo")
        else:
            require("rules" not in view, "legacy receipt drift")
        views[rules] = view
    require(len({v["snapshot"] for v in views.values()}) == len(MODERN), "v3 cross-rule collision")
    public_receipts(t, parent, views)
    current = t.core("check", "--rules", "v0.8")
    require(current["snapshot"] not in snapshots.values(), "new rule snapshot collision")
    default = t.core("check")
    require(default["schema"] == "core.agent.v1" and default.get("rules") == "v0.8"
            and default["snapshot"] == current["snapshot"],
            "default rule or JSON schema drift")
    fast = t.core("check", "--no-suggestions")
    extended = t.core("check", "--schema", "core.agent.v2", "--no-suggestions")
    require(fast["schema"] == "core.agent.v1" and extended["schema"] == "core.agent.v2"
            and fast["snapshot"] == extended["snapshot"] == default["snapshot"]
            and fast["coverage"] == extended["coverage"] == default["coverage"], "view drift")
    for old, new in permutations(VERSIONS, 2):
        t.core("check", "--rules", old)
        for cmd in ("query", "impact"):
            bad = t.core(cmd, t.symbol, "--rules", new, "--stats",
                         "--snapshot", snapshots[old], rc=2)
            require(bad["status"] == "STALE" and not ({"result", "cache"} & bad.keys()), cmd)
        now = t.core("check", "--rules", new, "--stats")
        require(now["cache"]["read"] == "configuration" and not now["cache"]["reused"],
                "old proof reused")
        for cmd in ("query", "impact"):
            hit = t.core(cmd, t.symbol, "--rules", new, "--stats", "--snapshot", snapshots[new])
            require(hit["cache"]["read"] == "same" and hit["cache"]["reused"]
                    and hit["snapshot"] == snapshots[new] and hit["result"]["id"] == t.symbol,
                    "same rule hit")
            if cmd == "query":
                require(hit["result"]["evidence"] == "verified", "same rule evidence")
    t.core("check", "--rules", "v9", rc=3)
    t.core("check", "--rules", "v0.2", "--rules", "v0.3", rc=3)
    directed = len(VERSIONS) * (len(VERSIONS) - 1)
    print(f"{len(VERSIONS)} rule identities, {2 * directed} stale lookups, "
          f"{directed} cold transitions and {2 * directed} warm hits passed", flush=True)

    counterexamples(t, parent)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve())
