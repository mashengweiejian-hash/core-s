import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch

from board import APP, COLS, DOC, FILES, ROOT, SDK, SOURCES, TARGETS, encode, sha
import oracle

PIN = "f3976f3f13717604f9cc12715bae8af123c7bb19"
RELEASE_BASE = "5b2e1e7bd722d05dc987839909f4a8bdb749f81a"
LOCK = json.loads((DOC / "event-board.lock.json").read_bytes())
VERSIONS = {"Cargo.lock": 2, "logic/Cargo.toml": 1, "other/Cargo.toml": 1}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).strip().decode()


def original(app, dest):
    for name in FILES:
        raw = (app / name).read_bytes()
        if name in VERSIONS:
            assert raw.count(b'1.0.0"') == VERSIONS[name]
            raw = raw.replace(b'1.0.0"', b'0.8.0"')
        assert sha(raw) == LOCK["inputs"][name], name
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def registration(tree):
    if not __debug__:
        raise RuntimeError("assertions required")
    assert re.fullmatch("[0-9a-f]{40}", tree)
    assert git("merge-base", PIN, RELEASE_BASE) == PIN
    assert git("merge-base", RELEASE_BASE, "HEAD") == RELEASE_BASE
    assert not git("diff", "--name-only", PIN, "--", "docs/v1.0/capabilities.*",
                   "docs/v1.0/event-board.lock.json", "scripts/event_board/board.py", "scripts/event_board/oracle.py")
    assert not git("diff", "--name-only", tree, "--", *LOCK["tools"], "examples/event-board")
    assert set(git("diff", "--name-only", PIN, tree, "--", "examples/event-board").splitlines()) == {
        "examples/event-board/" + path for path in VERSIONS}
    assert SDK == LOCK["sdk"] and TARGETS == LOCK["targets"]
    sdk = {}
    for name, old in SDK.items():
        path = "crates/" + name
        assert git("rev-parse", PIN + ":" + path) == old
        assert git("diff", "--name-only", PIN, tree, "--", path) == path + "/Cargo.toml"
        manifest = (ROOT / path / "Cargo.toml").read_bytes()
        prior = subprocess.check_output(["git", "show", PIN + ":" + path + "/Cargo.toml"], cwd=ROOT)
        assert manifest == prior.replace(b'0.8.0"', b'1.0.0"') != prior
        sdk[name] = git("rev-parse", tree + ":" + path)
    inputs = {f: sha((APP / f).read_bytes()) for f in FILES}
    assert set(inputs) == set(LOCK["inputs"])
    assert {k: sha(v.encode()) for k, v in SOURCES.items()} == LOCK["variants"]
    assert list(SOURCES) == LOCK["order"] and COLS == LOCK["fields"] and not LOCK["host_exceptions"]
    tools = {p: git("rev-parse", tree + ":" + p) for p in LOCK["tools"]}
    assert {p: git("rev-parse", PIN + ":" + p) for p in tools} == LOCK["tools"]
    assert sha(encode(LOCK["tools"])) == LOCK["tool"]
    tool = sha(encode(tools))
    files = tuple((DOC / ("capabilities." + e)).read_bytes() for e in ("json", "md"))
    assert list(map(sha, files)) == [LOCK["json"], LOCK["markdown"]]
    with tempfile.TemporaryDirectory() as tmp:
        original(APP, Path(tmp))
        with patch.object(oracle, "APP", Path(tmp)):
            assert files == oracle.reference(LOCK["tool"])
            bound = oracle.reference(tool)
    assert [dict(r, tool=tool) for r in json.loads(files[0])] == json.loads(bound[0])
    record = dict(release_base=RELEASE_BASE, original=PIN, original_tool=LOCK["tool"],
                  source_lock=sha((DOC / "event-board.lock.json").read_bytes()),
                  sdk=sdk, inputs=inputs, tools=tools, tool=tool,
                  json=sha(bound[0]), markdown=sha(bound[1]),
                  **{k: LOCK[k] for k in ("fields", "rows", "roots")})
    return record, bound


if __name__ == "__main__":
    tree, = sys.argv[1:]
    record, _ = registration(tree)
    sys.stdout.buffer.write(json.dumps(record, sort_keys=True, indent=2).encode() + b"\n")
