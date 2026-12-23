"""Real proof-cache and stale-query isolation, including non-default versions."""
from itertools import permutations
from pathlib import Path
import tempfile
import json
from e2e import ROOT, Trial, require
from v04.mixed.lab import snapshot

VERSIONS = ("v0.1", "v0.2", "v0.3", "v0.4", "v0.5")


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
    t.src.write_bytes(t.original.replace("#[core_contracts::entry(use_units)]\n", "").encode())
    snapshots = {}
    for rules in VERSIONS:
        doc = t.core("check", "--rules", rules, "--stats")
        require(doc["status"] == "PASS" and doc["cache"]["published"], "missing proof")
        require(not doc["cache"]["reused"], "cross-version hit")
        snapshots[rules] = doc["snapshot"]
    require(len(set(snapshots.values())) == len(VERSIONS), "snapshot collision")
    views = {}
    for rules in ("v0.4", "v0.5"):
        view = t.core("check", "--rules", rules, "--schema", "core.agent.v3", "--preview-cache", "off")
        require(view["schema"] == "core.agent.v3" and view["status"] == "PASS"
                and view["snapshot"] != snapshots[rules], "v3 selection isolation")
        views[rules] = view["snapshot"]
    require(views["v0.4"] != views["v0.5"], "v3 cross-rule collision")
    default = t.core("check")
    require(default["schema"] == "core.agent.v1" and default["snapshot"] == snapshots["v0.4"],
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
        hit = t.core("query", t.symbol, "--rules", new, "--stats", "--snapshot", snapshots[new])
        require(hit["cache"]["read"] == "same" and hit["cache"]["reused"]
                and hit["result"]["evidence"] == "verified", "same rule hit")
    t.core("check", "--rules", "v9", rc=3)
    t.core("check", "--rules", "v0.2", "--rules", "v0.3", rc=3)
    directed = len(VERSIONS) * (len(VERSIONS) - 1)
    print(f"{len(VERSIONS)} rule identities, {2 * directed} stale lookups, "
          f"{directed} cold transitions and {directed} warm hits passed", flush=True)

    # Bind identical counterexample inputs under each rule independently.
    t.src.write_bytes(t.faults()[3].encode())
    for old, new in permutations(("v0.4", "v0.5")):
        failure = t.core("verify", t.symbol, "--rules", old, "--seed", "7", rc=1)
        require(failure["status"] == "COUNTEREXAMPLE", "control counterexample")
        case = failure["l2"]["ce_id"]
        require(t.core("replay", case, "--rules", old, rc=1)["l2"]["reproduced"], "same-rule replay")
        other = t.core("replay", case, "--rules", new, rc=2)
        require(other["l2"]["reason"] == "REPLAY_BINDING_CHANGED", "cross-rule replay")
    print("L2: two same-rule reproductions and two cross-rule refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve())
