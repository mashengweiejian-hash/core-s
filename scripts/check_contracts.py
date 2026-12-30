"""Offline checks for the public contract set. No generated archive edits."""
import ast
import json
from pathlib import Path
import re
import sys
import tomllib
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/v1.0"


def main():
    assert __debug__
    links = tables = 0
    for name in ("CONTRACT", "DIFF", "SESSION", "GUARDS", "MIGRATION"):
        assert (DOCS / (name + ".md")).is_file()
    for path in DOCS.glob("*.md"):
        fenced, width = False, None
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("```"):
                fenced = not fenced
            if fenced:
                continue
            for href in re.findall(r"\]\(([^()\s]+)\)", line):
                name = unquote(href.split("#", 1)[0])
                if not name or ":" in name:
                    continue
                target = (path.parent / name).resolve()
                assert target.is_relative_to(ROOT) and target.exists(), (path.name, name)
                links += 1
            if not line.startswith("|"):
                width = None
                continue
            cells = re.split(r"(?<!\\)\|", line.strip())[1:-1]
            if width is None:
                tables += 1
                width = len(cells)
            assert width > 0 and line.endswith("|") and len(cells) == width, (path.name, line[:30])
        assert not fenced
    values = json.loads((ROOT / "editors/vscode/package.json").read_bytes())
    choice = values["contributes"]["configuration"]["properties"]["coreS.rules"]
    assert choice["enum"] == ["v0.8", "v1.0"] and choice["default"] == "v1.0"
    assert values["version"] == "1.0.0"
    for path in (ROOT / "crates").glob("*/Cargo.toml"):
        pkg = tomllib.loads(path.read_text(encoding="utf-8"))["package"]
        assert pkg["version"] == "1.0.0" and pkg["publish"] is False
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        for rel in re.findall(r"\bscripts/[A-Za-z_0-9/.-]+\.py\b", path.read_text(encoding="utf-8")):
            assert (ROOT / rel).is_file(), rel
    for folder in ("scripts", "skills/core-rust/scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            ast.parse(source)
            for line in source.splitlines():
                if re.search(r"""['"]v0\.[1-6]['"]""", line):
                    assert path.name in {"check_migration.py", "check_readonly.py", "check_bare.py",
                                         "accept.py"} and any(s in line for s in
                        ("REJECTED", "denied(", "for invalid", "bad-negotiation", "historical =", "bad = invoke")), path
    if "--quiet" not in sys.argv:
        print("G3-RECORD", json.dumps(dict(case="contracts", links=links, tables=tables, contracts=5,
                                          active_legacy_rules=0)))


if __name__ == "__main__":
    main()
