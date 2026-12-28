"""Offline specification. Does not call the engine or read runtime receipts."""
from .source import CONFIG, TARGETS, input_digest, matrix

ROOTS = ("has_elements", "enqueue", "peek", "front", "has_newline", "read_budget",
         "irq_enqueue", "dequeue")
CASES = ("saved", "removed", "locked", "opaque", "denied")


def expected(case, name, tag):
    boundary = {"irq_enqueue": "irq", "dequeue": "spin"}.get(name)
    if case == "locked" and name == "front":
        boundary = "spin"
    if boundary:
        key = boundary+"-"+tag
        if case == "denied":
            return "U", key, "UNKNOWN/BOUNDARY_UNAPPROVED", "no-owner-grant"
        return "T", key, "-", "external-hardware"
    if case == "removed" and name in ("front", "peek"):
        return "F", "-", "PANIC/OUT_OF_BOUNDS", "-"
    if case == "opaque" and name == "front":
        return "U", "-", "UNKNOWN/UNMODELED_ASM", "opaque-operation"
    return "V", "-", "-", "-"


def reference():
    rows = []
    for target, tag in TARGETS.items():
        for case in CASES:
            for name in ROOTS:
                grade, boundary, diagnostic, why = expected(case, name, tag)
                rows.append(dict(id=f"{tag}.{case}.{name}", rules="v0.8", target=target,
                                 input_sha256=input_digest(case), config=CONFIG, grade=grade,
                                 boundary=boundary, diagnostic=diagnostic, uncovered=why,
                                 exit=1 if case == "removed" else 2))
    return matrix(rows)
