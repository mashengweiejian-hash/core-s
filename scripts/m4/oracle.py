"""Specification and replayable independent reference. Never imports generator or checker."""
from collections import Counter

FAMILIES = ("group", "match", "write", "arithmetic", "error", "window", "fold")
OPS = ("MUST_EXIT", "ALLOC", "PANIC")
NATIVE = ("ownership", "occupied", "identity", "interruption")
SHAPES = {
    "group": ("nested", "self", "absolute", "alias"),
    "match": ("fall-through", "early", "option", "try"),
    "write": ("child", "parent", "callee", "subobject"),
    "arithmetic": ("add", "subtract", "signed", "checked"),
    "error": ("identity", "wide", "signed-wide", "call"),
    "window": ("first", "short-circuit", "last", "zero"),
    "fold": ("plus", "minus", "late", "residual"),
    "MUST_EXIT": ("private-parent", "policy", "wrong-context", "withdrawn"),
    "ALLOC": ("purpose", "binding", "conditional", "new-effect"),
    "PANIC": ("lossy", "fallback", "exit", "inactive"),
}
LIMITS = {
    "group": ("wildcard", "re-export"),
    "match": ("borrow", "binding"),
    "write": ("mutable-alias", "complex-lvalue"),
    "arithmetic": ("discarded", "domain-budget"),
    "error": ("custom", "implicit"),
    "window": ("dynamic-width", "state"),
    "fold": ("chain", "non-scalar"),
}


def names():
    for f in NATIVE:
        for arm in ("control", "challenge"):
            yield "G1", f, 0, arm
    for f in FAMILIES:
        for i in range(4):
            for arm in ("safe", "fault"):
                yield "G3", f, i, arm
        for i in range(2):
            yield "G3", f, i, "outside"
    for f in OPS:
        for i in range(4):
            for arm in ("offered", "empty"):
                yield "G4", f, i, arm


def specification():
    rows = list(names())
    assert len(set(rows)) == 102 and Counter(x[0] for x in rows) == {"G1": 8, "G3": 70, "G4": 24}
    return dict(rows=rows, shapes=SHAPES, outside=LIMITS)


def semantic(f, i, arm, p):
    if arm == "outside":
        return dict(code="UNKNOWN", boundary=LIMITS[f][i], path=[])
    root = p["lib"]+"::"+p["run"]
    path = [root]
    bad = arm == "fault"
    why = None
    if f == "group":
        witness = [p["provider"], p["probe"]]
        code = "ALLOC" if bad else "PASS"
        path += [p["provider"]+"::bay::deck::"+p["probe"], "Box::new"]
    elif f in ("match", "error"):
        witness = ["None" if (f == "error" or i == 2) else "Err(0)"]
        if f == "match" and i == 3:
            witness = ["Ok(0)", "None"]
        live = True
        events = ["return", "release"] if bad else ["release", "return"]
        for event in events:
            if event == "return":
                break
            live = False
        code = "MUST_EXIT" if live else "PASS"
        path += (["?@", "Err"] if f == "error" else
                 [["arm 0=false", "arm 1"], ["return@"], ["arm 1"], ["?@", "None"]][i])
        path += ["Open"]
    elif f == "write":
        # Guard certified the old value. Check the field selected after the mutation.
        k = p["k"]
        witness = {"before": 255-k, "write": "parent" if i == 1 else ("counter" if bad else "sibling"), "amount": k}
        n = 255 if bad else (0 if i == 1 else 255-k)
        code = "PANIC" if n+k > 255 else "PASS"
        why = "OVERFLOW"
    elif f == "arithmetic":
        lo, hi = (-128, 127) if i == 2 else (0, 255)
        def fails(x, d):
            z = x-d if i == 1 else x+d
            if i == 0:
                guard = d > 0 and x <= hi-d+int(bad)
            elif i == 1:
                guard = d > 0 and ((x < d) if bad else (x >= d))
            elif i == 2:
                guard = d < 0 and (bad or x >= lo-d)
            else:
                guard = (lo <= z <= hi) != bad
            return guard and not lo <= z <= hi
        witness = next(([x,d] for x in range(lo, hi+1) for d in range(lo, hi+1)
                        if fails(x,d)), None)
        code = "PANIC" if witness else "PASS"
        why = "OVERFLOW"
    elif f == "window":
        width = 0 if bad and i == 3 else p["k"]
        index = width if bad and i != 3 else max(0, width-1)
        witness = [p["byte"]]*width
        code = "PANIC" if width == 0 or index >= len(witness) else "PASS"
        why = "ZERO_WINDOW" if not width else "OUT_OF_BOUNDS"
        if width:
            path.append("windows("+str(width)+")")
    elif f == "fold":
        low, high = -(1 << 63), (1 << 63)-1
        witness = [low, 1, -1] if i == 1 else [high, 1, -1]
        total = 0
        for n in witness:
            total = total-n if i == 1 else total+n
            if not low <= total <= high:
                break
        assert not low <= total <= high
        if i == 3:
            code = "MUST_EXIT" if bad else "PASS"
            path += ["try_fold: first overflow", "None", "Open"]
        else:
            code = "PANIC" if bad else "PASS"
            why = "OVERFLOW"
            path.append("try_fold")
    else:
        raise AssertionError(f)
    assert (code != "PASS") == bad
    return dict(code=code, path=path if bad else [], reason=why if bad else None,
                witness=witness if bad else None)


def action(f, i, arm, p):
    if arm == "empty":
        return []
    name, arg = p["op"], p["arg"]
    key = p["lib"]+"::"+name
    out = dict(symbol=key, call_path="crate::"+name, arguments=[arg],
               guarantees=["no_alloc", "no_panic"], behavior="UNVERIFIED")
    if f == "MUST_EXIT":
        out.update(kind="insert", consumes=[arg],
                   establishes=[dict(resource=arg, terminal="Closed")])
        out["guarantees"].append("must_consume")
    else:
        out.update(kind="replace", propagate=f == "PANIC")
        if f == "ALLOC" and i == 2:
            out.update(nonzero=[0])
    return [out]
