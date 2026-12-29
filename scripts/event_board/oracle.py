"""Paper expectations. Do not import the candidate or any receipt reader."""
from board import APP, ROOTS, SOURCES, TARGETS, digest, matrix


def expected(name, case, tag):
    if name == "Field::encode" and case in ("lost", "off"):
        return "-", "-", "-", "contract-removed" if case == "lost" else "feature-disabled"
    if name == "dispatch" or (case == "locked" and name == "front"):
        if case == "denied":
            return "U", "spin-"+tag, "UNKNOWN/BOUNDARY_UNAPPROVED", "no-owner-grant"
        return "T", "spin-"+tag, "-", "external-hardware"
    if case == "opaque" and name == "front":
        return "U", "-", "UNKNOWN/UNMODELED_ASM", "opaque-operation"
    if case == "copy" and name == "Field::encode":
        return "F", "-", "PANIC/LENGTH_MISMATCH", "checked"
    if (case == "endian" and name == "Field::decode") or (case == "bounds" and name in ("front", "peek")):
        return "F", "-", "PANIC/OUT_OF_BOUNDS", "checked"
    return "V", "-", "-", "checked"


def reference(tool):
    rows = []
    for target, tag in TARGETS.items():
        for case, body in SOURCES.items():
            feature = "-" if case == "off" else "proof"
            key = digest(APP, body, feature, case != "denied")
            for name in ROOTS:
                grade, boundary, diagnostic, why = expected(name, case, tag)
                rows.append(dict(id=f"{tag}.{case}.{name}", rules="v1.0", target=target,
                                 package="logic", library="logic", feature=feature, input=key, tool=tool,
                                 grade=grade, boundary=boundary, diagnostic=diagnostic, coverage=why,
                                 exit=1 if case in ("bounds", "endian", "copy") else 2,
                                 omitted="boot/bin,other/lib:OUTSIDE_SELECTED_LIBRARY"))
    assert len(rows) == len({r["id"] for r in rows}) == 162
    return matrix(rows)
