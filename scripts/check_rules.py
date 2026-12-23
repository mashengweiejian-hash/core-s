"""Real proof-cache and stale-query isolation, including non-default versions."""
from itertools import permutations
from pathlib import Path
import tempfile
from e2e import Trial, require

VERSIONS = ("v0.1", "v0.2", "v0.3", "v0.4")


def check(parent):
    t = Trial(parent, "starter")
    t.src.write_bytes(t.original.replace("#[core_contracts::entry(use_units)]\n", "").encode())
    snapshots = {}
    for rules in VERSIONS:
        doc = t.core("check", "--rules", rules, "--stats")
        require(doc["status"] == "PASS" and doc["cache"]["published"], "missing proof")
        require(not doc["cache"]["reused"], "cross-version hit")
        snapshots[rules] = doc["snapshot"]
    require(len(set(snapshots.values())) == len(VERSIONS), "snapshot collision")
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
    print("Four rule identities, 24 stale lookups, 12 cold transitions and 12 warm hits passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve())
