"""Host-side, in-memory views. Only the operation and symbol come from the assistant.

The trusted host supplies an immutable publication, the independently pinned
operator policy and a live, local state accessor. No discovery or refresh here.
"""
import hashlib
import json
from types import SimpleNamespace

import agent

RULE = "v0.8"
SCHEMA = "core.readonly.v1"
DIFF_STATES = ("NO_REGRESSION", "REGRESSION", "INCOMPARABLE", "ERROR")


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _symbols(raw):
    # Strict, in-memory subset of agent.policy. No grants for operations or L2.
    doc = agent.decode(raw)
    agent.require(set(doc) == {"symbols", "bindings", "paths", "terminals", "numeric_actions", "boundaries"})
    agent.require(doc["numeric_actions"] is False)
    agent.require(all(doc[k] == [] for k in ("bindings", "paths", "terminals", "boundaries")))
    names = doc["symbols"]
    agent.require(type(names) is list and all(agent.valid(agent.SYMBOL, n) for n in names))
    agent.require(len(names) == len(set(names)))
    return set(names)


def _committed(wire, code, symbols):
    # Accept only the public broker's narrow shape. Never consume a raw Git report.
    doc = agent.decode(wire)
    agent.require(type(code) is int and code in range(4))
    expected = dict(schema="core.diff.v1", view="public", command="diff", status=DIFF_STATES[code],
                    rules=RULE, exit_code=code, includes_uncommitted=False, l2_executed=False)
    changes = doc.pop("changes")
    agent.require(_encode(doc) == _encode(expected) and type(changes) is list)
    allowed = set()
    for change in changes:
        agent.require(set(change) == {"symbol", "layer", "reason"})
        name, layer, reason = change["symbol"], change["layer"], change["reason"]
        agent.require(reason in agent.DIFF_REASONS[layer] and agent.valid(agent.SYMBOL, name))
        agent.require(layer != "regressions" or code == 1)
        if name in symbols:
            allowed.add((name, layer, reason))
    return dict(status=expected["status"], exit_code=code, source="committed",
                includes_uncommitted=False, changes=[dict(symbol=n, layer=k, reason=v)
                                                     for n, k, v in sorted(allowed)])


def _editor(wire, code, method, name, symbols, state):
    snap = state["snapshot"]
    agent.require(agent.valid(agent.SNAPSHOT, snap) and name in symbols)
    reply = SimpleNamespace(stdout=wire, returncode=code)
    raw = agent.receipt(reply, [method, name, "--snapshot", snap], "core.agent.v1", RULE)
    agent.require(raw["status"] == state["status"] and raw["snapshot"] == snap)
    rules = agent.narrow_scope(raw, {"symbols": symbols})
    agent.require(name in rules["symbols"])
    # Failure publications cannot supply a successful database. Never turn
    # their private paths, counts or arbitrary cause text into public facts.
    if raw["status"] in ("UNKNOWN", "REJECT"):
        return dict(source="editor", status=raw["status"], evidence="NONE",
                    reason="WORKSPACE_INCOMPLETE" if code == 2 else "WORKSPACE_REJECTED")
    agent.require(raw["status"] == "PASS" and code == 0)
    raw["diagnostics"] = []
    row = agent.project(raw, rules)["result"]
    if method == "impact":
        return dict(source="editor", status="FOUND", symbol=row["id"], evidence="L1_INDEX",
                    direct=sorted(set(row["direct"])), transitive=sorted(set(row["indirect"])))
    return dict(source="editor", status="FOUND", symbol=row["id"],
                evidence="L1" if row["verified"] else "UNVERIFIED",
                no_alloc=row["no_alloc"], no_panic=row["no_panic"], calls=sorted(set(row["calls"])))


def read(method, symbol=None, *, published, current, policy, wire, returncode, rules):
    """Return a fresh narrow projection or a cause with no prior evidence.

    published is the trusted host's stamp at receipt time. current() returns
    its current stamp for this subscription, including local trust and policy
    generation. Both are private and must never come from a model request.
    """
    def empty(status):
        return dict(schema=SCHEMA, rules=RULE, status=status)

    def fence(stamp):
        now = current()
        if now is None:
            return empty("STALE")
        if now["trusted"] is not True or now["connected"] is not True:
            return empty("DENIED")
        if method != "diff" and now["state"]["status"] == "DRAFT":
            return empty("DRAFT")
        if _encode(now) != stamp:
            return empty("STALE")
        return None

    try:
        agent.require(rules == RULE and method in ("query", "impact", "diff"))
        if published is None:
            return empty("STALE")
        stamp = _encode(published)
        blocked = fence(stamp)
        if blocked:
            return blocked
        pin = agent.decode(stamp)
        agent.require(pin["rules"] == RULE and pin["method"] == method and pin["symbol"] == symbol)
        agent.require(type(pin["policy_epoch"]) is int and pin["policy_epoch"] >= 0)
        agent.require(type(policy) is bytes and hashlib.sha256(policy).hexdigest() == pin["policy_sha256"])
        agent.require(type(wire) is bytes and hashlib.sha256(wire).hexdigest() == pin["receipt_sha256"])
        symbols = _symbols(policy)
        state = pin["state"]
        if method == "diff":
            agent.require(symbol is None and set(state) == {"base", "head"})
            agent.require(all(agent.valid(r"[0-9a-f]{40}|[0-9a-f]{64}", k) for k in state.values()))
            agent.require(len(state["base"]) == len(state["head"]))
            view = _committed(wire, returncode, symbols)
        else:
            agent.require(type(state["uri"]) is str and state["uri"].startswith("file:///"))
            agent.require(type(state["epoch"]) is str and state["epoch"])
            agent.require(type(state["generation"]) is int and state["generation"] >= 0)
            agent.require(type(state["versions"]) is dict and state["versions"] and
                          all(type(v) is int and v >= 0 for v in state["versions"].values()))
            if state["status"] not in ("PASS", "REJECT", "UNKNOWN"):
                return empty("STALE")
            view = _editor(wire, returncode, method, symbol, symbols, state)
        return fence(stamp) or dict(schema=SCHEMA, rules=RULE, freshness="CURRENT",
                                    scope="permitted_subset", method=method, **view)
    except (AttributeError, KeyError, ValueError, TypeError, IndexError, OSError, RuntimeError, StopIteration):
        return empty("DENIED")
