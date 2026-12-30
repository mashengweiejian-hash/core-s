"""Read-only RC input checks. Never create a run directory or launch a batch."""
import json
import re
from board import DOC, ROOT, TARGETS, encode, sha
from trial import REPAIR
from m2_measure import RULE, SELECT, preflight
from published import HOSTS, SUMS

HOST_FIELDS = {"toolchain", "components", "candidate", "published", "sdk", "deps", "vsix", "policy"}
STAGES = ("preflight", "functional", "cost", "observe", "seal")


def joint(manifest, recipe):
    """Validate a prospective operator-supplied lock, without acquiring it."""
    assert set(manifest) == {"batch", "commit", "tree", "recipe", "stages", "hosts"}
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", manifest["batch"])
    assert all(re.fullmatch("[0-9a-f]{40}", manifest[k]) for k in ("commit", "tree"))
    assert manifest["recipe"] == sha(encode(recipe)) and tuple(manifest["stages"]) == STAGES
    assert set(manifest["hosts"]) == set(HOSTS)
    for host, pins in manifest["hosts"].items():
        assert set(pins) == HOST_FIELDS
        assert pins["published"] == HOSTS[host][1] != pins["candidate"]
        assert pins["sdk"] == sha(encode(REPAIR["sdk"])) and set(pins["components"]) == set(TARGETS)
        assert all(re.fullmatch("[a-f0-9]{64}", digest) for digest in
                   [*pins["components"].values(), *(pins[k] for k in HOST_FIELDS-{"components"})])
    assert len({p["vsix"] for p in manifest["hosts"].values()}) == 1
    return sha(encode(manifest))


def inspect(lock, emit):
    spec = json.loads((DOC/"observation.lock.json").read_bytes())
    assert spec == dict(rules="v1.0", package="logic", lib=True, features=["proof"], targets=list(TARGETS),
                        inputs={k: lock["variants"][k] for k in ("saved", "bounds")},
                        selection=sha(encode(lock)), observations=["cold", "warm-edit", "build", "configuration"],
                        samples=9, statistics=["count", "p50", "p95", "max", "errors"], threshold=None)
    assert SUMS == "3dc41580eeb4c42c45ceb1b83d9fb61c2a7de2b356f4c400158fe2b1bf113285"
    assert RULE == SELECT["rules"] == "v0.8"
    pins = preflight()
    paths = ("scripts/rc_guard/control.py", "scripts/rc_guard/watch.py", "scripts/rc_guard/check.py",
             "scripts/m2_measure.py", "scripts/m2_bench.py", "scripts/published.py", "scripts/cost_inputs.py",
             "scripts/event_board/readiness.py", "scripts/event_board/registration.py", "docs/v1.0/GATES.md", "docs/v1.0/PLAN.md")
    recipe = dict(tool_registration=sha((DOC/"event-board-tool.lock.json").read_bytes()), inputs=spec, workload=pins, published=SUMS, tools=HOSTS, rules=RULE,
                  scripts={p:sha((ROOT/p).read_bytes()) for p in paths})
    # Schema-only probe. Never issue real admission or persist a launch marker.
    hosts = {h:dict.fromkeys(HOST_FIELDS, "a"*64) for h in HOSTS}
    for h, p in hosts.items():
        p.update(components=dict.fromkeys(TARGETS, "b"*64), published=HOSTS[h][1], sdk=sha(encode(REPAIR["sdk"])))
    probe = dict(batch="synthetic", commit="c"*40, tree="d"*40, recipe=sha(encode(recipe)),
                 stages=STAGES, hosts=hosts)
    joint(probe, recipe)
    for key in ("components", "vsix", "published", "sdk", "policy"):
        broken = json.loads(encode(probe))
        del broken["hosts"]["Linux"][key]
        try:
            joint(broken, recipe)
        except AssertionError:
            continue
        raise AssertionError("accepted incomplete lock")
    emit("readiness", recipe=probe["recipe"], paired=RULE, published=SUMS, observation=spec,
         stages=STAGES, missing_rejected=5, formal_batches=0, measured_pairs=0)
