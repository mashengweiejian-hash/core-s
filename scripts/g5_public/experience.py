"""Single-declaration LSP tasks on an additional copy of a real published library."""
import csv
import os
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from cohort import m0, replay, require, sha
import check_lsp as lsp

LIB = "ricemath-combinatorics-0.1.0"
SOURCE = Path("src/necklace.rs")
PREFIX = "ricemath_combinatorics::necklace::"
# Entry, one independently known reverse edge, workspace status, diagnostic.
TASKS = [("alphabet", "count", "PASS", "PASS"),
         ("rotated", "least_rotation", "REJECT", "PANIC"),
         ("count", "necklace_count", "UNKNOWN", "UNKNOWN")]
EDIT = "// G5 public edit\n"


def prepare(base, cli, catalog, archive):
    env = {k: v for k, v in m0.prepare(base, cli).items() if not k.startswith("GIT_")}
    env["RUSTUP_TOOLCHAIN"] = "stable"
    for key in ("CARGO_TARGET_DIR", "CORE_SESSION_TEST_BARRIER", "RUSTC_WRAPPER",
                "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_TARGET", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)
    for name in ("rustc", "cargo"):
        p = subprocess.run(["rustup", "which", "--toolchain", "stable", name], cwd=base,
                           env=env, capture_output=True, timeout=30, check=True)
        env[name.upper()] = str(Path(p.stdout.decode().strip()).resolve(strict=True))

    # Verify the installed pair but do not inject a compiler override.
    compiler = Path(env.pop("RUSTC"))
    assert compiler.parent == Path(env["CARGO"]).parent
    env["PATH"] = str(compiler.parent) + os.pathsep + env["PATH"]
    replay.frozen_sdk(base)
    meta = catalog["projects"][LIB]
    app = m0.unpack(archive, LIB, meta["archive"], base)
    require(sha(app / "Cargo.toml") == meta["manifest"] and sha(app / "Cargo.lock") == meta["pristine_lock"]
            and json.loads((app / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"] == meta["revision"],
            "unexpected public project identity")
    selected = m0.selection(app, meta)
    m0.patch(app, m0.inputs(app), replay.addition(catalog["policy"]), {})
    m0.execute(["cargo", "generate-lockfile", "--offline"], app, env, base / "lock")
    require(replay.original_lock(app / "Cargo.lock") == meta["marked_lock"], "SDK lock mismatch")
    return app, env, selected


def declaration(text, name):
    match, = re.finditer(r"(?m)^(?:pub(?:\(crate\))? )?(?:const )?fn (" + re.escape(name) + r")\b", text)
    return lsp.span(text, name, "utf-16", match.start(1))


def site(text, at, shifted):
    file, line, column = at.split(":")
    assert file == SOURCE.as_posix()
    # Frozen table coordinates are one-based bytes with annotations removed.
    line = int(line) - 1 + 1 + int(shifted)
    prefix = text.splitlines()[line].encode()[:int(column) - 1].decode()
    return dict(line=line, character=len(prefix.encode("utf-16-le")) // 2)


def inspect(client, src, version, text, event, expected, caller):
    root, code, reason = (expected[k] for k in ("symbol", "code_m5", "first_m5"))
    start = declaration(text, root.split("::")[-1])
    doc = lsp.document(src, version)
    loc = dict(uri=doc["uri"], range=start)
    args = dict(lsp.nav(src, version, event), symbol=root)
    diagnostic = client.diagnostics.get(doc["uri"], {})
    actual = start
    if code == "PASS":
        assert not diagnostic.get("diagnostics")
        client.call(lsp.NAV, args, -32803)
    else:
        assert diagnostic["version"] == version
        issue, = diagnostic["diagnostics"]
        actual = issue["range"]
        assert actual["start"] == site(text, expected["at_m5"], text.startswith(EDIT))
        witness = client.call(lsp.NAV, args)
        data = issue["data"]
        assert issue["code"] == witness["code"] == code
        assert data["symbol"] == witness["symbol"] == root
        assert data["reason"] == witness["reason"] == reason
        assert data["path"] == witness["path"] and data["path"][0] == root
        assert witness["site"] == dict(uri=doc["uri"], range=actual)
        assert witness["hops"][0] == dict(symbol=root, location=loc)
        assert witness["complete"] == (code != "UNKNOWN")
        if code == "UNKNOWN":
            assert data["missing"] == witness["missing"] and reason in data["missing"]

    hover = client.call(lsp.HOVER, dict(textDocument=doc, position=start["start"]))
    evidence = "verified" if code == "PASS" else code
    scope = ("this declared root under the current frozen build" if code == "PASS"
             else "no successful standalone proof")
    value = hover["contents"]["value"]
    assert hover["range"] == start and value.startswith(root + "\n")
    assert "no_panic" in value and f"Evidence: L1 {evidence} (v0.8)\nScope: {scope}" in value

    # Select the actual finding (or the proven declaration), not a supplied symbol.
    del args["symbol"]
    hit = client.call("core/impact", dict(args, position=actual["start"]))
    assert hit["symbol"] == root
    target, = [edge for edge in hit["direct"] if edge["symbol"] == PREFIX + caller]
    destination = declaration(text, caller)
    assert target["location"] == dict(uri=doc["uri"], range=destination)
    follow = client.call(lsp.HOVER, dict(textDocument=doc, position=destination["start"]))
    assert follow["range"] == destination and follow["contents"]["value"].startswith(PREFIX + caller + "\n")
    return dict(code=code, reason=reason, evidence=evidence, scope=scope,
                location=actual, caller=caller, destination=destination, impact_complete=hit["complete"],
                uncovered=len(hit["uncovered"]), location_error_utf16=0)


def ms(end, start):
    return round((end - start) / 1_000_000, 3)


def run(cli, catalog, archive):
    with (replay.DOC / "tables/m5-roots.csv").open(encoding="utf-8", newline="") as f:
        reference = {r["symbol"]: r for r in csv.DictReader(f) if r["project"] == LIB}
    records = []
    with tempfile.TemporaryDirectory(prefix="lsp97-") as temp:
        base = Path(temp).resolve(strict=True)
        app, env, selected = prepare(base, cli, catalog, archive)
        before = m0.inputs(app)
        src = app / SOURCE
        lines = before[SOURCE].splitlines(keepends=True)
        version = 1
        with lsp.editor(base, env, app) as client:
            # The public cohort is a historical v0.8 control.
            client.authorize(app, True, rules=replay.RULE)
            client.open(src, version)
            last = client.expect(app, "STALE")
            for name, caller, status, code in TASKS:
                symbol = PREFIX + name
                row, expected = selected[symbol], reference[symbol]
                assert row["file"] == SOURCE.as_posix() and expected["code_m5"] == code
                at = row["line"] - 1
                annotated = b"".join(lines[:at] + [m0.ATTR] + lines[at:]).decode()
                assert annotated.encode().replace(m0.ATTR, b"") == before[SOURCE]
                for step, text in (("initial", annotated), ("shift", EDIT + annotated), ("restore", annotated)):
                    print("LSP", name, step, flush=True)
                    version += 1
                    t0 = time.monotonic_ns()
                    client.change(src, version, text)
                    client.expect(app, "DRAFT")
                    assert not client.diagnostics.get(src.as_uri(), {}).get("diagnostics")
                    src.write_bytes(text.encode())
                    t1 = time.monotonic_ns()
                    client.save(src)
                    event = client.complete(app, status)
                    t2 = time.monotonic_ns()
                    assert event["generation"] > last["generation"] and event["snapshot"] != last.get("snapshot")
                    last = event
                    result = inspect(client, src, version, text, event, expected, caller)
                    t3 = time.monotonic_ns()
                    if step == "restore":
                        assert result == records[-2]["inspection"] and src.read_bytes() == annotated.encode()
                    records.append(dict(entry=symbol, step=step, version=version, generation=event["generation"],
                                        status=status, inspection=result, save_ms=ms(t2, t1),
                                        inspect_ms=ms(t3, t2), total_ms=ms(t3, t0)))
        src.write_bytes(before[SOURCE])
        assert all((app / rel).read_bytes() == data for rel, data in before.items())
    return dict(project=LIB, archive_sha256=sha(archive), rules="v0.8", encoding="utf-16",
                source=SOURCE.as_posix(), tasks=len(TASKS), saves=len(records), events=records)
