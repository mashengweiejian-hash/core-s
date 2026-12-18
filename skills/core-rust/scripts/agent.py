#!/usr/bin/env python3
"""Trusted local broker. No uploads. Only reconstruct a small public JSON view."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMMANDS = {"check", "query", "impact", "verify", "replay"}
STATUS = {"PASS", "REJECT", "UNKNOWN", "STALE", "AMBIGUOUS", "NOT_FOUND",
          "BOUNDED_PASS", "COUNTEREXAMPLE", "ERROR", "NOT_RUN"}
CODES = {"MUST_EXIT", "MUST_REPEAT", "PANIC", "ALLOC", "UNKNOWN", "STALE"}
REASONS = {"NON_CONSTANT_OFFSET", "ERROR_CONVERSION", "UNSUPPORTED_SLICE",
           "UNSUPPORTED_EXPRESSION", "MISSING_CONTRACT", "L1_REQUIRED",
           "ADAPTER_BUILD_FAILED", "UNPAID_AT_DROP", "STALE", "NO_ADAPTER",
           "UNBOUND_ADAPTER", "REPLAY_BINDING_CHANGED", "UNSUPPORTED_IMPORT"}
NAME = r"[A-Za-z_][A-Za-z0-9_]*"
SYMBOL = NAME + "(?:::" + NAME + ")+"
SNAPSHOT = r"s_[0-9a-f]{64}"
CE = r"ce_[0-9a-f]{64}"


def valid(fmt, value):
    return isinstance(value, str) and re.fullmatch(fmt, value)


def require(ok):
    if not ok:
        raise ValueError("invalid input")


def policy(path):
    # This file belongs to the local operator. Never learn names from diagnostics.
    data = json.loads(Path(path).read_bytes())
    require(set(data) == {"symbols", "bindings", "paths", "terminals", "numeric_actions"})
    for key, pattern in (("symbols", SYMBOL), ("bindings", NAME),
                         ("paths", r"(?:::)?"+SYMBOL), ("terminals", NAME)):
        require(type(data[key]) is list and all(valid(pattern, v) for v in data[key]))
        data[key] = set(data[key])
    require(type(data["numeric_actions"]) is bool)
    return data


def operations(diag, rules):
    rows = []
    for op in diag.get("available_operations", []):
        if op.get("symbol") not in rules["symbols"] or op.get("call_path") not in rules["paths"]:
            continue
        args, consumed, effects = op["arguments"], op["consumes"], op["establishes"]
        if any(type(a) is not list for a in (args, consumed, effects)):
            continue
        if not set(args+consumed) <= rules["bindings"]:
            continue
        if not effects or any(e.get("resource") not in consumed or
                              e.get("terminal") not in rules["terminals"] for e in effects):
            continue
        rows.append(dict(symbol=op["symbol"], call_path=op["call_path"],
                         arguments=args, consumes=consumed,
                         establishes=[dict(resource=e["resource"], terminal=e["terminal"]) for e in effects]))
    return rows


def diagnostic(d, rules):
    if d.get("severity") == "warning":
        return None
    if d.get("source") == "rustc":
        return {"code": "RUSTC"}
    item = {"code": d["code"] if d.get("code") in CODES else "OTHER"}
    if d.get("reason") in REASONS:
        item["reason"] = d["reason"]
    if d.get("symbol") in rules["symbols"]:
        item["symbol"] = d["symbol"]
        if item["code"] == "MUST_EXIT":
            item["available_operations"] = operations(d, rules)
            item["operation_scope"] = "permitted_subset"
    return item


def l2_view(raw, rules):
    require(raw.get("status") in STATUS)
    info = {"status": raw["status"]}
    if raw.get("reason") in REASONS:
        info["reason"] = raw["reason"]
    if raw.get("symbol") not in rules["symbols"]:
        return info
    info["symbol"] = raw["symbol"]
    if valid(CE, raw.get("ce_id")):
        info["ce_id"] = raw["ce_id"]
    if type(raw.get("reproduced")) is bool:
        info["reproduced"] = raw["reproduced"]
    if type(raw.get("attempts")) is int:
        info["attempts"] = raw["attempts"]
    record = raw.get("counterexample")
    if record and rules["numeric_actions"]:
        # Optional, only for domains whose unsigned test arguments are public.
        public = []
        domain = record["domain"]["ops"]
        for step in record["minimal"]["sequence"]:
            i, args = step["op"], step["args"]
            require(type(i) is int and 0 <= i < len(domain))
            symbol = domain[i]["symbol"]
            if symbol not in rules["symbols"]:
                return info
            require(type(args) is list and all(type(x) is int and 0 <= x < 2**64 for x in args))
            public.append({"symbol": symbol, "args": args})
        info["sequence"] = public
    return info


EFFECTS = {"no_alloc", "no_panic", "must_consume"}


def canonical(rows):
    # Filter first. Neither multiplicity nor internal traversal order is public.
    return [json.loads(v) for v in sorted({json.dumps(x, sort_keys=True) for x in rows})]


def suggestions(d, rules):
    kind = "insert" if d["code"] == "MUST_EXIT" else "replace"
    required = {"MUST_EXIT": "must_consume", "ALLOC": "no_alloc", "PANIC": "no_panic"}[d["code"]]
    for op in d["available_operations"]:
        if (op.get("symbol") not in rules["symbols"] or op.get("call_path") not in rules["paths"]
                or op.get("kind") != kind or op.get("behavior") not in ("UNVERIFIED", "BOUNDED_PASS")):
            continue
        args, effects = op.get("arguments"), op.get("guarantees")
        if (type(args) is not list or not set(args) <= rules["bindings"] or type(effects) is not list
                or required not in effects or not set(effects) <= EFFECTS):
            continue
        if kind == "insert":
            safe = operations({"available_operations": [op]}, rules)
            if not safe:
                continue
            row = safe[0]
        else:
            if type(op.get("propagate")) is not bool:
                continue
            row = dict(symbol=op["symbol"], call_path=op["call_path"], arguments=args,
                       propagate=op["propagate"])
            if "nonzero" in op:
                bounds = op["nonzero"]
                if type(bounds) is not list or not all(type(i) is int and 0 <= i < len(args) for i in bounds):
                    continue
                row["nonzero"] = sorted(set(bounds))
        row.update(kind=kind, guarantees=sorted(set(effects)), behavior=op["behavior"])
        yield row


def public_v2(j, rules):
    require(j["command"] == "check" and j["status"] in STATUS)
    errors = []
    for d in j["diagnostics"]:
        if d["severity"] == "warning":
            continue
        if d["source"] == "rustc":
            errors.append({"code": "RUSTC"})
            continue
        if d.get("public_root") is not True or d.get("symbol") not in rules["symbols"]:
            continue
        item = {"symbol": d["symbol"], "code": d["code"] if d["code"] in CODES else "OTHER"}
        if item["code"] in ("MUST_EXIT", "PANIC", "ALLOC"):
            state = d.get("operations_status")
            require(state in ("complete", "incomplete", "disabled"))
            item.update(operation_scope="permitted_subset", operations_status=state,
                        available_operations=canonical(suggestions(d, rules))
                        if d.get("public_site") is True and state == "complete" else [])
        errors.append(item)
    out = dict(schema="core.public.v2", command="check", status=j["status"],
               diagnostics=canonical(errors))
    if valid(SNAPSHOT, j.get("snapshot")):
        out["snapshot"] = j["snapshot"]
    return out


def project(j, rules):
    if j["schema"] == "core.agent.v2":
        return public_v2(j, rules)
    require(j["schema"] == "core.agent.v1" and j["command"] in COMMANDS and j["status"] in STATUS)
    out = dict(schema="core.public.v1", command=j["command"], status=j["status"])
    if valid(SNAPSHOT, j.get("snapshot")):
        out["snapshot"] = j["snapshot"]
    out["diagnostics"] = [v for d in j["diagnostics"] if (v := diagnostic(d, rules))]
    if j.get("result") is not None:
        r = j["result"]
        require(r["id"] in rules["symbols"])
        public = {"id": r["id"]}
        if j["command"] == "query":
            require(r["visibility"] == "pub")
            public["verified"] = r.get("evidence") == "verified"
            for k in ("no_alloc", "no_panic"):
                public[k] = r["declared"].get(k) is True
            public["l2_declared"] = bool(r["declared"].get("pending_l2"))
            fields = ("calls",)
        else:
            fields = ("direct", "indirect", "dependencies", "interface_change_candidates",
                      "body_change_recheck", "interface_revalidation")
        for k in fields:
            require(type(r[k]) is list)
            public[k] = [x for x in r[k] if x in rules["symbols"]]
        public["scope"] = "public_projection_only"
        out["result"] = public
    if j.get("l2"):
        out["l2"] = l2_view(j["l2"], rules)
    return out


def run(argv):
    # No arbitrary Cargo flags or forwarding of parse errors, stderr, or raw stdout.
    rules = policy(os.environ.get("CORE_PUBLIC_POLICY", "core-public.json"))
    command, *rest = argv
    require(command in COMMANDS)
    args = [command]
    if command != "check":
        target = rest.pop(0)
        require(valid(CE, target) if command == "replay" else target in rules["symbols"])
        args.append(target)
    if command == "verify":
        require(rest[:1] == ["--seed"] and valid("[0-9]{1,20}", rest[1]) and int(rest[1]) < 2**64)
        args.extend(rest[:2])
        rest = rest[2:]
    if rest:
        require(len(rest) == 2 and rest[0] == "--snapshot" and valid(SNAPSHOT, rest[1]))
        args.extend(rest)
    version = os.environ.get("CORE_AGENT_SCHEMA", "core.agent.v1")
    require(version in ("core.agent.v1", "core.agent.v2"))
    if version == "core.agent.v2":
        require(command == "check")
        grant = {k: sorted(rules[k]) for k in ("symbols", "bindings", "paths", "terminals")}
        args.extend(["--rules", "v0.3", "--schema", version, "--operation-policy",
                     json.dumps(grant, separators=(",", ":"))])
    p = subprocess.run(["cargo", "core", *args, "--json"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=180,
                       env=dict(os.environ, CARGO_NET_OFFLINE="true"))
    require(p.returncode in (0, 1, 2, 3))
    raw = json.loads(p.stdout)
    require(raw["schema"] == version)
    value = project(raw, rules)
    require(value["command"] == command)
    require((p.returncode == 0) == (value["status"] in {"PASS", "BOUNDED_PASS"}))
    return p.returncode, value


if __name__ == "__main__":
    try:
        rc, data = run(sys.argv[1:])
        text = json.dumps(data, ensure_ascii=True)
    except Exception:
        rc, text = 3, '{"schema":"core.public.v1","status":"ERROR","code":"PUBLIC_VIEW_UNAVAILABLE"}'
    print(text)
    sys.exit(rc)
