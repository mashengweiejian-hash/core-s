"""Run the immutable event board in a fresh, offline owner account."""
import json
import shutil
import subprocess
from pathlib import Path

from check_bare import Trial, invoke
from check_guards import EXPIRES, GRADES, SCHEMA, counts
from check_library import Gate
from g4.fixture import Queue
from board import (APP, BASE, COLS, DOC, FILES, PREFIX, ROOT, ROOTS, SDK, SOURCE,
                   SOURCES, TARGETS, digest, encode, matrix, sha)
from oracle import reference

LOCK = json.loads((DOC/"event-board.lock.json").read_bytes())
PIN = "f3976f3f13717604f9cc12715bae8af123c7bb19"
MANIFEST = "examples/event-board/Cargo.toml"
CHANGE = (DOC/"event-board-tool.lock.json").read_bytes()
REPAIR = json.loads(CHANGE)
TOOL_LOCK_SHA = "fda4897cd0ba8b544a5b08e649227541321236d046191c94c4b96072e1df65f9"


def emit(test, **data):
    print("G4-V10", encode(dict(test=test, **data)).decode(), flush=True)


def preflight():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).strip().decode()
    assert git("merge-base", PIN, "HEAD") == PIN
    assert not git("diff", "--name-only", PIN, "--", "examples/event-board", "docs/v1.0/capabilities.*",
                   "docs/v1.0/event-board.lock.json", "scripts/event_board/board.py", "scripts/event_board/oracle.py")
    assert {f: sha((APP/f).read_bytes()) for f in FILES} == LOCK["inputs"]
    assert {k: sha(v.encode()) for k, v in SOURCES.items()} == LOCK["variants"]
    assert list(SOURCES) == LOCK["order"] and COLS == LOCK["fields"] and not LOCK["host_exceptions"]
    assert SDK == LOCK["sdk"] and TARGETS == LOCK["targets"]
    tool = {p: git("rev-parse", "HEAD:"+p) for p in LOCK["tools"]}
    assert sha(CHANGE) == TOOL_LOCK_SHA and REPAIR["original"] == PIN
    assert sha((DOC/"event-board.lock.json").read_bytes()) == REPAIR["source_lock"]
    assert {p:git("rev-parse", PIN+":"+p) for p in tool} == LOCK["tools"]
    assert sha(encode(LOCK["tools"])) == LOCK["tool"] == REPAIR["original_tool"]
    assert git("merge-base", REPAIR["revision"], "HEAD") == REPAIR["revision"]
    assert {p:git("rev-parse", REPAIR["revision"]+":"+p) for p in tool} == tool
    assert tool == REPAIR["tools"] and sha(encode(tool)) == REPAIR["tool"]
    assert all(LOCK[k] == REPAIR[k] for k in ("fields", "rows", "roots"))
    assert all(git("rev-parse", "HEAD:crates/"+k) == v for k,v in SDK.items())
    assert not git("diff", "--name-only", "HEAD", "--", *tool)
    files = tuple((DOC/("capabilities."+e)).read_bytes() for e in ("json", "md"))
    assert files == reference(LOCK["tool"])
    assert list(map(sha, files)) == [LOCK["json"], LOCK["markdown"]]
    emit("lock", revision=PIN, rows=LOCK["rows"], roots=LOCK["roots"], digests=list(map(sha, files)))
    # The original recipe is immutable. The supplement is restricted to
    # the executable source identity, and cannot supply any verdicts.
    bound = reference(REPAIR["tool"])
    assert list(map(sha, bound)) == [REPAIR["json"], REPAIR["markdown"]]
    assert [dict(r, tool=REPAIR["tool"]) for r in json.loads(files[0])] == json.loads(bound[0])
    emit("tool", revision=REPAIR["revision"], tool=REPAIR["tool"], previous=LOCK["tool"],
         registration=TOOL_LOCK_SHA, digests=list(map(sha, bound)))
    return bound


def project(q, d, case, t):
    p, c = d["platform"], d["coverage"]
    counts(d)
    s = c["scope"]
    assert d["rules"] == "v1.0" and p["triple"] == t and not d["cache"]["reused"]
    assert p["pointer_width"] == 64 and p["panic"] == "abort" and p["endian"] == "little"
    assert p["abi"] == ("softfloat" if t.endswith("-softfloat") else "") and p["overflow_checks"]
    assert p["cfg"] and p["toolchain"] and p["graph"] and p["libraries"]
    assert "logic" in p["target_units"] and set(p["target_units"]) <= {"logic", "spin"}
    assert s == p["scope"] and s["workspace_complete"] is False and d["l2"]["executed"] is False
    selected = s["selected"]
    assert selected["kind"] == ["lib"]
    omitted = s["uncovered"]
    assert len(omitted) == 2 and {x["reason"] for x in omitted} == {"OUTSIDE_SELECTED_LIBRARY"}
    outside = ",".join(sorted(x["target"]["package"]+"/"+x["target"]["kind"][0] for x in omitted))
    feature = ",".join(sorted(s["features"])) or "-"
    source = q.src.read_bytes()
    assert source == SOURCES[case].encode()
    key = digest(q.app, source.decode(), feature, bool(json.loads(q.lab.policy.read_bytes())["boundaries"]))
    assert set(d["roots"]) <= {PREFIX+x for x in ROOTS}
    rows, locations = [], {}
    for name in ROOTS:
        symbol = PREFIX+name
        r = d["roots"].get(symbol)
        if r is None:
            assert name == "Field::encode" and (feature == "-" or b"cfg_attr" not in source)
            grade = ids = diag = "-"
            why = "feature-disabled" if feature == "-" else "contract-removed"
        else:
            assert GRADES[r["evidence"]] == r["grade"]
            grade = r["grade"][-2]
            sites = r["boundaries"]
            assert all(x["guard"]["target"] == t and x["digest"] for x in sites)
            ids = ",".join(sorted(x["id"] for x in sites)) or "-"
            diag = ",".join(sorted({x["code"]+"/"+x["reason"] for x in r["reasons"]})) or "-"
            why = {"V": "checked", "F": "checked", "T": "external-hardware",
                   "U": "no-owner-grant" if sites else "opaque-operation"}[grade]
            at = source.index(("fn "+name.split("::")[-1]+"(").encode())+3
            locations[name] = dict(declaration=at, grade=grade, sites=ids, reasons=diag)
            if grade == "F":
                issue = next(x for x in d["diagnostics"] if x.get("symbol") == symbol and x["severity"] == "error")
                span = issue["span"]
                assert issue["level"] == "L1" and issue["path"] and Path(span["file"]) == Path(SOURCE)
                lo, hi = span["start"], span["end"]
                assert 0 <= lo < hi <= len(source) and issue["path"][0] == symbol
                token = {"copy": b"copy_from_slice", "endian": b"[fallback]", "bounds": b"q.slots[slot]"}[case]
                assert token in source[lo:hi] and issue["code"]+"/"+issue["reason"] == diag
                locations[name].update(file=Path(span["file"]).as_posix(), site=[lo, hi], path=issue["path"])
        rows.append(dict(id=f"{TARGETS[t]}.{case}.{name}", rules=d["rules"], target=p["triple"],
                         package=selected["package"], library=selected["name"], feature=feature,
                         input=key, tool=REPAIR["tool"], grade=grade, boundary=ids, diagnostic=diag,
                         exit=d["strict_exit_code"], coverage=why, omitted=outside+":"+omitted[0]["reason"]))
    return rows, locations


class Board(Trial):
    git = Queue.git
    compile = Gate.compile
    mixed = True

    def __init__(self, base):
        base.mkdir()
        super().__init__(base)
        self.app = self.root = self.repo/"examples/event-board"
        shutil.copytree(APP, self.app, ignore=shutil.ignore_patterns("target"))
        self.src, self.manifest = self.app/SOURCE, self.app/"Cargo.toml"
        self.sdk = self.repo/"crates/core-contracts/src/lib.rs"
        self.env.update(RUSTUP_TOOLCHAIN="stable", RUSTUP_AUTO_INSTALL="0",
                        GIT_AUTHOR_DATE="2025-01-02T00:00:00Z", GIT_COMMITTER_DATE="2025-01-02T00:00:00Z")
        self.pins, self.docs, self.commits = {}, {}, {}
        self.tool = sha(self.cli.read_bytes())
        self.git("init", "-q")
        self.git("add", "Cargo.toml", "crates", "examples/event-board")
        for k in ("saved", "endian", "copy", "bounds", "locked", "opaque", "lost", "restore", "same"):
            self.source(SOURCES.get(k, BASE))
            self.git("add", "examples/event-board/"+SOURCE)
            self.git("commit", "--allow-empty", "-qm", k)
            self.commits[k] = self.git("rev-parse", "HEAD")
        assert all(self.git("rev-parse", "HEAD:crates/"+k) == v for k, v in SDK.items())
        emit("revisions", ids=self.commits, cli=self.tool, sdk=SDK)

    def cold(self, t, case):
        args = [self.cli, "check", "--cold", "--stats", "--no-suggestions", "--rules", "v1.0",
                "--json", *SCHEMA, "--target", t, "-p", "logic", "--lib"]
        if case != "off":
            args += ["--features", "proof"]
        p = subprocess.run(args, cwd=self.app, env=self.env, capture_output=True, timeout=180)
        assert p.stdout and not p.stderr
        d = json.loads(p.stdout)
        if not d.get("roots"):
            emit("blocked", variant=case, target=t, code=p.returncode,
                 reasons=[x.get("reason") for x in d.get("diagnostics", [])])
        assert d["strict_exit_code"] == p.returncode and d["roots"] and d["l2"]["executed"] is False
        return d

    def review(self):
        self.lab.install({}, build={})
        for t, tag in TARGETS.items():
            for case, source in SOURCES.items():
                if case == "denied":
                    continue
                assert sha(source.encode()) == LOCK["variants"][case]
                self.source(source)
                d = self.cold(t, case)
                for name in (["dispatch", "front"] if case == "locked" else ["dispatch"]):
                    root = PREFIX+name
                    site, = d["roots"][root]["boundaries"]
                    assert site["id"] == "spin-"+tag and site["guard"]["target"] == t
                    grant = self.pins.setdefault(site["id"], dict(display=True, generation=1, expires=EXPIRES, grants={}))
                    pins = grant["grants"].setdefault(root, [])
                    if site["digest"] not in pins:
                        pins.append(site["digest"])
        self.source(BASE)
        self.lab.install(self.pins, build={})

    def score(self, n, files):
        self.review()
        rows = []
        for i, t in enumerate(TARGETS):
            for case, source in SOURCES.items():
                self.source(source)
                if case == "denied":
                    self.lab.install({}, build={})
                event = self.compile("check", t, "" if case == "off" else "proof", unconditional_sdk=True)
                assert event["features"] == ([] if case == "off" else ["proof"])
                if case == "saved":
                    emit("build", target=t, iteration=n, event=self.compile("build", t), bins=0)
                d = self.docs[t, case] = self.cold(t, case)
                actual, sites = project(self, d, case, t)
                rows.extend(actual)
                emit("cold", target=t, iteration=n, variant=case, snapshot=d["snapshot"], graph=sha(encode(d["platform"]["graph"])),
                     event=event, roots=sites, status=d["status"], code=d["strict_exit_code"], bins=0, l2=False)
                if case == "saved":
                    continue
                self.source(BASE)
                if case == "denied":
                    self.lab.install(self.pins, build={})
                saved = self.docs[t, "saved"]
                restored = self.cold(t, "saved")
                assert d["snapshot"] != saved["snapshot"]
                assert all(restored[k] == saved[k] for k in ("snapshot", "coverage", "status", "roots", "diagnostics"))
            other = list(TARGETS)[(i+1) % 3]
            assert self.cold(other, "saved")["snapshot"] != saved["snapshot"] == self.cold(t, "saved")["snapshot"]
            emit("restore", target=t, other=other, iteration=n, changes=8)
        assert len(rows) == LOCK["rows"] and sum(r["grade"] != "-" for r in rows) == LOCK["roots"]
        got = matrix(rows)
        for suffix, data in zip(("json", "md"), got):
            (self.base/("actual."+suffix)).write_bytes(data)
        if got != files:
            for ref, row in zip(json.loads(files[0]), rows):
                if ref != row:
                    emit("mismatch", row=row["id"], fields=[k for k in ref if ref[k] != row[k]], actual=row)
                    break
            raise AssertionError("MATRIX")
        # Compare the exact original serialization as an additional check,
        # after full new-identity comparison, never instead of that check.
        assert all(r["tool"] == REPAIR["tool"] for r in rows)
        original = matrix([dict(r, tool=LOCK["tool"]) for r in rows])
        assert original == tuple((DOC/("capabilities."+ext)).read_bytes() for ext in ("json","md"))
        assert sha(self.cli.read_bytes()) == self.tool
        emit("matrix", iteration=n, rows=len(rows), digests=list(map(sha, got)), original=list(map(sha, original)))
        return got

    def fixtures(self):
        expected = {t: {k: dict(status=d["status"], snapshot=d["snapshot"], input=sha(SOURCES[k].encode()),
                                grades={sym:r["grade"] for sym,r in d["roots"].items()},
                                issues=[dict(code=x["code"], reason=x["reason"], start=x["span"]["start"],
                                             end=x["span"]["end"]) for x in d["diagnostics"]
                                        if x.get("source") == "core" and x["code"] == "PANIC"],
                                scope=d["coverage"]["scope"],
                                counts=[d["coverage"][key] for key in "VTUF"])
                        for (tr,k),d in self.docs.items() if tr == t} for t in TARGETS}
        return dict(mixed=True, good=BASE, sources=SOURCES, targets=list(TARGETS), expected=expected)
