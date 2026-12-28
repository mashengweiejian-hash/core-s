"""Diagnostics only. Never used to select the version or decide a test outcome."""
import hashlib
import json
from pathlib import Path
import re


def fingerprint(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def public(value):
    # Only public schema keys, positions, counters and fixed status enums are literal.
    if isinstance(value, dict):
        return {k if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,50}", k) else fingerprint(k):
                public(v) for k, v in value.items()}
    if isinstance(value, list):
        return list(map(public, value))
    if isinstance(value, str) and value not in (
        "UNKNOWN", "PASS", "REJECT", "CONDITIONAL", "ERROR", "UNRESOLVED_CALL",
        "error", "unknown", "warning", "core", "rustc", "L1", "L2",
        "v0.1", "v0.2", "v0.3", "v0.4", "v0.5", "v0.6"
    ):
        return fingerprint(value)
    return value


def build_index(authenticated):
    """Deduplicate redacted subtrees. Call only on rows matching public frozen hashes."""
    nodes = {}

    def intern(value):
        if isinstance(value, dict):
            entry = {k: intern(v) for k, v in sorted(value.items())}
        elif isinstance(value, list):
            entry = list(map(intern, value))
        else:
            entry = value
        encoded = json.dumps(entry, separators=(",", ":"))
        return nodes.setdefault(encoded, len(nodes))

    roots = {key: intern(public(obj)) for key, obj in sorted(authenticated.items())}
    return "\n".join([*nodes, json.dumps(roots, separators=(",", ":")), ""])


def references():
    # JSON lines in postorder. Every container references earlier node numbers.
    nodes = []
    for line in Path(__file__).with_name("fields.jsonl").read_text().splitlines():
        value = json.loads(line)
        if isinstance(value, dict):
            value = {k: nodes[i] for k, i in value.items()}
        elif isinstance(value, list):
            value = [nodes[i] for i in value]
        nodes.append(value)
    return nodes[-1]


def differences(before, after, path="$"):
    if type(before) is type(after) and isinstance(before, (list, dict)):
        if isinstance(before, list):
            before, after = dict(enumerate(before)), dict(enumerate(after))
        for k in sorted(before.keys() | after.keys()):
            part = f"[{k}]" if isinstance(k, int) else "." + k
            yield from differences(before.get(k, "<missing>"), after.get(k, "<missing>"), path + part)
    elif type(before) is not type(after) or before != after:
        yield dict(field=path, expected=before, actual=after)
