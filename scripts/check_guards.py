"""G3. Disposable offline adapters and owner policy, no linked hardware."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile

from check_bare import ARM, X86, ATTR, NO, SAFE, Trial, invoke
from check_lsp import editor, HOVER, document, nav, span
from check_session import denied
from session_client import Client
from v04.mixed import lab as scalar

V, T, U, F = "verified", "trusted_boundary", "unknown", "violation"
GRADES = {V: "PROVED (V)", T: "TRUSTED (T)", U: "UNKNOWN (U)", F: "REJECT (F)"}
EXPIRES = 1893456000
SCHEMA = ("--schema", "core.agent.v3")
TARGETS = dict(host=None, arm=ARM, x86=X86)
SPECS = {
    "spin": ("SpinLockGuard", "lock,owner", "exclusive-owner", "acquire-release", "try_lock", "unlock"),
    "irq": ("IrqGuard", "cpu,context,level,saved", "current-cpu-saved-state", "lifo", "disable", "restore"),
}


def emit(case, **data):
    print("G3-RECORD", json.dumps(dict(case=case, **data), sort_keys=True, separators=(",", ":")), flush=True)


def provider(key, profile):
    ty, fields, _, _, begin, end = SPECS[key]
    typed = ",".join(f"{k}:u64" for k in fields.split(","))
    stored = ",".join(f"self.{k}" for k in fields.split(","))
    body = f"""#![no_std]
pub struct {ty} {{ {typed}, live:bool }}
unsafe extern "C" {{
    fn {key}_begin({typed})->bool;
    fn {key}_end({typed});
}}
pub fn {begin}({typed})->Option<{ty}> {{
    if unsafe {{ {key}_begin({fields}) }} {{
        Some({ty} {{ {fields}, live:true }})
    }} else {{None}}
}}
pub fn {end}(g:&mut {ty},{typed}) {{
    unsafe {{ {key}_end({fields}) }}
    g.live=false;
}}
"""
    if profile != "manual":
        terminal = f"if self.live {{ unsafe {{ {key}_end({stored}) }} self.live=false; }}"
        if profile == "empty":
            terminal = ""
        if profile == "flag":
            terminal = "self.live=false;"
        body += f"impl Drop for {ty} {{fn drop(&mut self) {{{terminal}}}}}\n"
    return body


def proposal(key, target, roots, profile):
    ty, scope, pre, order, begin, end = SPECS[key]
    args = ",".join(["u64"] * len(scope.split(",")))
    return dict(id=key, kind="guard", family=ty, owner="reviewer", review="record-1",
                binding="meter::"+key, package=key, source="path", package_version="0.7.0",
                version="1", path=begin, release=end, target=target, drop=profile,
                signature=f"({args})->Option<{ty}>;(&mut {ty},{args})->()",
                scope=scope, order=order, precondition=pre, reads=[scope], writes=[scope],
                invalidates=[scope], no_alloc=True, no_panic=True, no_callback=True, no_unwind=True,
                roots=["meter::"+r for r in roots], returns=["meter::take_"+key],
                generation=1, expires=EXPIRES)


def counts(d):
    c = d["coverage"]
    nums = [c[k] for k in "VTUF"]
    v, t, u, f = nums
    assert c["complete"] and sum(nums) == c["R"] and abs(c["V_over_R"] - v / c["R"]) < 1e-10
    expected = ("REJECT", 1) if f else ("UNKNOWN", 2) if u else ("CONDITIONAL", 2) if t else ("PASS", 0)
    assert (d["status"], d["strict_exit_code"]) == expected
    return nums


def case_source(kind):
    text = NO + SAFE
    expected = dict(probe=V)
    names = {}
    for key, (ty, fields, _, _, begin, end) in SPECS.items():
        params = ",".join(f"{k}:u64" for k in fields.split(","))
        call = f"{key}::{begin}({fields})"
        release = f"{key}::{end}(&mut g,{fields});"
        acquire = f"let Some(mut g)={call} else {{return false;}};"
        names[key] = []

        def root(label, body, state=T, ret="bool"):
            nonlocal text
            name = label+"_"+key
            names[key].append(name)
            expected[name] = state
            text += ATTR + f"pub fn {name}({params})->{ret} {{{body}}}\n"

        if kind in ("ok", "baseline"):
            root("direct", acquire + release + "true" if kind == "ok" else "true")
            root("via", f"direct_{key}({fields})")
            root("early", acquire + "if " + fields.split(",")[0] + "==0 {return false;} true")
            root("moved", acquire + "let mut h=g;" + release.replace("&mut g", "&mut h") + "true")
            root("failed", f"let Some(g)={call} else {{return Err(1u8);}}; Err(2u8)", ret="Result<bool,u8>")
            text += f"fn take_{key}({params})->Option<{key}::{ty}> {{{call}}}\n"
            root("transferred", acquire.replace(call, f"take_{key}({fields})") + "true")
            if key == "irq":
                root("nested", "let Some(a)=irq::disable(cpu,context,0,saved) else {return false;};"
                               "let Some(b)=irq::disable(cpu,context,1,saved) else {return false;};true")
        elif kind == "bad":
            root("forgot", acquire + "core::mem::forget(g);true", F)
            root("twice", acquire + release + release + "true", F)
            root("wrong", acquire + release.replace(fields, "0,"+fields.split(",", 1)[1]) + "true", U)
            root("abort", acquire + "let _bad=" + fields.split(",")[0] + "+1;true", F)
            if key == "irq":
                root("wrong_saved", acquire + release.replace(",saved", ",0") + "true", U)
                root("wrong_context", acquire + release.replace(",context", ",0") + "true", U)
                root("wrong_level", acquire + release.replace(",level", ",0") + "true", U)
                root("order", "let Some(mut a)=irq::disable(cpu,context,0,saved) else {return false;};"
                              "let Some(b)=irq::disable(cpu,context,1,saved) else {return false;};"
                              "irq::restore(&mut a,cpu,context,0,saved);true", U)
            else:
                root("wrong_owner", acquire + release.replace(",owner", ",0") + "true", U)
                root("alias", acquire + acquire.replace("mut g", "h") + "true", U)
        else:
            root("leak", acquire + "true", U if kind == "flag" else F)
            root("paid", acquire + release + "true", U if kind == "flag" else T)
    return text, names, expected


class GuardTrial(Trial):
    def __init__(self, base, target):
        super().__init__(base)
        self.target = target
        self.triple = target or self.lab.host
        self.m = self.manifest.read_text().replace("[workspace]", '[workspace]\nexclude=["spin","irq"]')
        for key in SPECS:
            folder = self.app / key
            (folder / "src").mkdir(parents=True)
            (folder / "Cargo.toml").write_text(f'[package]\nname="{key}"\nversion="0.7.0"\nedition="2021"\npublish=false\n', newline="\n")
            self.m = self.m.replace("[dependencies]", '[dependencies]\n'+key+'={path="'+key+'"}')
        self.prepare("ok")
        invoke(["cargo", "generate-lockfile", "--offline"], self.app, self.env)
        self.lab.install({}, build={})

    def impl(self, key):
        return self.app / key / "src/lib.rs"

    def prepare(self, kind):
        self.text, names, self.expected = case_source(kind)
        self.source(self.text)
        self.rows = {}
        for key in SPECS:
            profile = kind if kind in ("manual", "empty", "flag") else "automatic"
            self.impl(key).write_bytes(provider(key, profile).encode())
            self.rows[key] = proposal(key, self.triple, names[key], profile)
        self.write()

    def write(self):
        m = self.m
        for row in self.rows.values():
            m += "\n[[workspace.metadata.core.trusted_boundary]]\n"
            m += "".join(f"{k}={json.dumps(v)}\n" for k, v in row.items())
        self.manifest.write_bytes(m.encode())

    def check(self, rc=2):
        return self.request(self.target, "check", *SCHEMA, "--no-suggestions", "--stats", rc=rc)

    def permits(self, unapproved):
        permits = {k: dict(generation=1, expires=EXPIRES, display=True, grants={}) for k in SPECS}
        for name, r in unapproved.get("roots", {}).items():
            for site in r["boundaries"]:
                permits[site["id"]]["grants"][name] = site["digest"]
        return permits

    def install(self, permits):
        self.lab.install(permits, build={})

    def validate(self, d, case, expected=None):
        want = expected or self.expected
        got = {n.split("::")[-1]: r["evidence"] for n, r in d.get("roots", {}).items()}
        reasons = [(x.get("symbol"), x["code"], x["reason"]) for x in d["diagnostics"]]
        mismatch = {k: (v, got.get(k)) for k, v in want.items() if v != got.get(k)}
        if got != want:
            emit("mismatch", stage=case, mismatch=mismatch, reasons=reasons[:16])
            raise AssertionError((case, list(mismatch)[:6], reasons[:3]))
        for r in d["roots"].values():
            assert r["grade"] == GRADES[r["evidence"]]
            if r["evidence"] == T:
                assert r["boundaries"] and all(x["guard"]["target"] == self.triple and not x["reason"] for x in r["boundaries"])
        emit(case, counts=counts(d), status=d["status"], exit=d["strict_exit_code"], roots=got)

    def chain(self):
        all_u = {k: U if v == T else v for k, v in self.expected.items()}
        d = self.check()
        self.validate(d, "unapproved", all_u)
        grants = self.permits(d)
        direct = copy.deepcopy(grants)
        for key, g in direct.items():
            g["grants"] = {n: v for n, v in g["grants"].items() if n == "meter::direct_"+key}
        self.install(direct)
        self.validate(self.check(), "direct_only", dict(all_u, direct_spin=T, direct_irq=T))
        self.install(grants)
        d = self.check()
        self.validate(d, "approved")
        assert not d["cache"]["reused"]
        for key in SPECS:
            r = d["roots"]["meter::transferred_"+key]
            ops = {s["operation"] for s in r["boundaries"][0]["sites"]}
            assert {"transfer", "acquire", "drop"} <= ops, ops
            impact = self.request(self.target, "impact", "boundary:"+key, "--snapshot", d["snapshot"], *SCHEMA)
            assert "meter::via_"+key in impact["result"]["dependent_roots"]
        if not self.target:
            verify = self.request(None, "verify", "meter::direct_spin", "--seed", "7", *SCHEMA, rc=2)
            assert verify["l2"]["executed"] is False
        self.install({})
        self.validate(self.check(), "revoked", all_u)
        self.install(grants)
        self.validate(self.check(), "reapproved")
        return grants

    def tamper(self, grants):
        def refused(stage):
            doc = self.check()
            assert doc["status"] == "UNKNOWN" and doc.get("coverage", {}).get("T", 0) == 0, stage
            if stage == "package" and self.target:
                assert [d["reason"] for d in doc["diagnostics"]] == ["UNBOUND_TARGET_POLICY"]
                assert "roots" not in doc and "result" not in doc
                return
            for k in ("direct_spin", "via_spin"):
                assert doc["roots"]["meter::"+k]["evidence"] == U, stage

        changes = dict(id="other", package="other", package_version="0.7.1", version="2",
                       path="acquire", release="release", family="IrqGuard", signature="changed",
                       source="registry", owner="other", review="other", generation=2, expires=1,
                       scope="other", target=ARM if self.target != ARM else X86, order="other",
                       precondition="other", reads=[], writes=[], invalidates=[], returns=[],
                       no_alloc=False, no_panic=False, no_unwind=False, no_callback=False,
                       roots=["meter::direct_spin"], binding="meter::wrong", drop="manual")
        for k, value in changes.items():
            row = self.rows["spin"]
            old = row[k]
            row[k] = value
            self.write()
            refused(k)
            row[k] = old
        self.write()
        for k in ("generation", "expires", "grants"):
            changed = copy.deepcopy(grants)
            for grant in changed.values():
                grant[k] = {} if k == "grants" else 0
            self.install(changed)
            refused(k)
        self.install(grants)
        emit("tamper", fields=sorted(changes), policy=["generation", "expires", "grants"])
        for key in SPECS:
            path = self.impl(key)
            original = path.read_bytes()
            for segment in ("begin", "end"):
                st = path.stat()
                updated = original.replace((key+"_"+segment).encode(), (key+"_"+segment.upper()).encode())
                assert updated != original
                path.write_bytes(updated)
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
                assert (path.stat().st_size, path.stat().st_mtime_ns) == (st.st_size, st.st_mtime_ns)
                d = self.check()
                for n in ("direct_", "via_"):
                    assert d["roots"]["meter::"+n+key]["evidence"] == U
                path.write_bytes(original)
        st = self.src.stat()
        self.source(self.text.replace("x,7", "x,8"))
        os.utime(self.src, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert (self.src.stat().st_size, self.src.stat().st_mtime_ns) == (st.st_size, st.st_mtime_ns)
        refused("caller")
        self.source(self.text)
        emit("same_size_mtime", operations=5)
        self.validate(self.check(), "restored")
        for row in self.rows.values():
            row["generation"] += 1
        self.write()
        refused("next_generation")
        renewed = self.permits(self.check())
        for permit in renewed.values():
            permit["generation"] = 2
        self.install(renewed)
        self.validate(self.check(), "renewed_generation")
        self.install(grants)
        refused("stale_permit")
        self.prepare("ok")

    def clients(self, grants):
        opts = dict(rules="v0.8", evidence="core.agent.v3", display_target=self.target or "host")
        if self.target:
            opts["target"] = self.target
        with Client(self.base, self.env) as client:
            denied({-32002}, client.call, "open", dict(root=str(self.app), trusted=True, rules="v0.8", evidence="core.agent.v3"))
            ws = client.open(self.app, rules="v0.8", target=self.target, receipts=True)
            limited = copy.deepcopy(grants)
            for row in limited.values():
                row["display"] = False
            self.install(limited)
            missing = client.check(ws)
            assert missing["status"] == "UNKNOWN" and missing["coverage"]["T"] == 0
            self.install(grants)
            client.invalidate(ws)
            data = client.check(ws)
            self.validate(data, "serve")
            saved = dict(scope=ws.scope, snapshot=data["snapshot"], symbol="meter::via_spin")
            assert client.call("query", saved)["report"]["result"]["grade"] == GRADES[T]
            impact = client.call("impact", dict(saved, symbol="boundary:spin"))["report"]["result"]
            assert "meter::via_spin" in impact["dependent_roots"]
            original = self.impl("spin").read_bytes()
            st = self.impl("spin").stat()
            self.impl("spin").write_bytes(original.replace(b"spin_end", b"SPIN_END"))
            os.utime(self.impl("spin"), ns=(st.st_atime_ns,st.st_mtime_ns))
            denied({-32001}, client.call, "impact", saved)
            self.impl("spin").write_bytes(original)
            client.invalidate(ws)
            data = client.check(ws)
            saved = dict(scope=ws.scope, snapshot=data["snapshot"], symbol="meter::via_spin")
            self.install({})
            denied({-32001}, client.call, "query", saved)
            client.invalidate(ws)
            self.install(grants)
            a = client.check(ws)
            args = dict(scope=ws.scope, snapshot=a["snapshot"], symbol="meter::via_spin")
            self.install({})
            self.install(grants)
            denied({-32001}, client.call, "query", args)
            self.install({})
            client.invalidate(ws)
            assert client.check(ws)["coverage"]["T"] == 0
            self.install(grants)
            client.invalidate(ws)
            late = client.begin(ws)
            previous = client.wait(late)
            if self.target:
                client.invalidate(ws, target=ARM if self.target != ARM else X86)
                assert not ws.visible
                assert client.check(ws)["coverage"]["T"] == 0
            client.invalidate(ws, target=self.target)
            assert client.check(ws)["coverage"]["T"] == data["coverage"]["T"]
            denied({-32001}, ws.render, late, previous)
            denied({-32001}, client.call, "query", saved)
            client.close(ws)
        emit("serve_revoked", denied=True, late=True, switch=bool(self.target))
        with editor(self.base, self.env, self.app) as ed:
            uri = self.app.as_uri()
            ed.authorize(self.app, False)
            ed.open(self.src, 1)
            ed.notify("core/revalidateTrust", dict(uri=uri))
            ed.sync()
            ed.send(id=ed.trust.pop(uri), result=dict(uri=uri, trusted=True, **opts))
            ed.expect(self.app, "STALE")
            ed.save(self.src)
            state = ed.complete(self.app, "CONDITIONAL")
            assert state["coverage"] == data["coverage"]
            ed.sync()
            diags = ed.diagnostics[self.src.as_uri()]["diagnostics"]
            assert any(i["data"]["receipt"]["grade"] == GRADES[T] for i in diags)
            position = span(self.text, "via_spin", ed.encoding)["start"]
            hover = dict(textDocument=document(self.src, 1), position=position)
            message = ed.call(HOVER, hover)["contents"]["value"]
            assert all(x in message for x in [GRADES[T], "spin", self.triple])
            args = dict(nav(self.src, 1, state), symbol="meter::direct_spin")
            assert "meter::via_spin" in ed.call("core/impact", args)["receipt"]["dependent_roots"]
            self.install({})
            assert ed.call(HOVER, hover) is None
            ed.call("core/impact", args, -32801)
            self.install(grants)
            ed.save(self.src)
            ed.complete(self.app, "CONDITIONAL")
            ed.notify("core/revokeTrust", dict(uri=uri))
            ed.expect(self.app, "RESTRICTED")
            assert ed.call(HOVER, hover) is None
        emit("lsp", hover=True, diagnostics=True, impact=True, revoked=True)

    def revisions(self):
        def git(*args):
            return invoke(["git", "-c", "core.autocrlf=false", "-c", "user.name=Fixture",
                           "-c", "user.email=fixture@example.invalid", "-c", "gc.auto=0",
                           "-c", "maintenance.auto=false", *args], self.repo, self.env).decode().strip()

        git("init", "-q")
        self.source(NO + SAFE + "".join(ATTR + line.split("{")[0] + ("{ Err(1u8) }\n" if "Result" in line else "{ true }\n") for line in self.text.splitlines() if line.startswith("pub fn ") and not line.startswith("pub fn probe")))
        git("add", "Cargo.toml", "crates", *["examples/starter/"+name for name in
                                            ("Cargo.toml", "Cargo.lock", "src", "tests", "spin", "irq")])
        git("commit", "-qm", "pure")
        base = git("rev-parse", "HEAD")
        self.source(self.text)
        git("add", "examples/starter/src")
        git("commit", "-qm", "conditional")
        head = git("rev-parse", "HEAD")
        d = self.request(self.target, "diff", "--base", base, "--head", head, rc=1)
        assert d["graph_complete"] and d["exit_code"] == 1
        for key in SPECS:
            for label in ("direct_", "via_"):
                name = "meter::"+label+key
                assert d["base"]["roots"][name]["grade"] == GRADES[V]
                assert d["head"]["roots"][name]["grade"] == GRADES[T]
        assert "VERIFIED_TO_TRUSTED" in json.dumps(d["records"])
        emit("diff", regression="VERIFIED_TO_TRUSTED", blocked=True)

    def conservative(self):
        self.prepare("ok")
        self.install({})
        for key in SPECS:
            ty, _, _, _, start, _ = SPECS[key]
            for shadow in (f"struct {ty};\n", f"fn {start}(){{}}\n"):
                self.source(self.text + shadow)
                d = self.check()
                assert d["status"] == "UNKNOWN" and d.get("coverage", {}).get("T", 0) == 0
                assert any("SHADOW" in x["reason"] for x in d["diagnostics"])
        self.source(self.text)
        # Try to freshly approve an adapter with an unmodeled callback or
        # a nominally identical type from a substitute implementation.
        for key in SPECS:
            path = self.impl(key)
            original = path.read_text()
            for extra in ("unsafe extern \"C\" {fn callback();}\n", "mod duplicate {pub struct "+SPECS[key][0]+";}\n"):
                changed = original
                if "callback" in extra:
                    changed = original.replace("g.live=false;", "unsafe {callback()} g.live=false;")
                path.write_bytes((changed+extra).encode())
                self.install({})
                self.install(self.permits(self.check()))
                d = self.check()
                assert d["roots"]["meter::direct_"+key]["evidence"] == U
                assert d["roots"]["meter::via_"+key]["evidence"] == U
                path.write_bytes(original.encode())
        self.install({})
        emit("substitution", shadow=4, callback=2, provider=2)

        self.source(NO + ATTR + "pub fn mmio(x:u64){unsafe{core::ptr::write_volatile(x as *mut u64, 0)}}\n"
                    + ATTR + "pub fn page(x:u64){unsafe{core::ptr::write(x as *mut u64, 1)}}\n"
                    + ATTR + 'pub fn raw(){unsafe{core::arch::asm!("nop")}}\n'
                    + ATTR + "pub fn overflow(x:u8)->u8{x+1}\n")
        self.validate(self.check(1), "hardware", dict(mmio=U, page=U, raw=U, overflow=F))
        self.source(NO + "struct A;\nunsafe impl core::alloc::GlobalAlloc for A {"
                    "unsafe fn alloc(&self,_:core::alloc::Layout)->*mut u8{core::ptr::null_mut()} "
                    "unsafe fn dealloc(&self,_:*mut u8,_:core::alloc::Layout){}}"
                    "#[global_allocator] static HEAP:A=A;\n"+SAFE)
        d = self.check()
        assert d["status"] == "UNKNOWN" and d.get("coverage", {}).get("T", 0) == 0
        emit("allocator", status=d["status"])
        if not self.target:
            self.source(ATTR + "pub fn io(x:i32){let _err=std::io::Error::from_raw_os_error(x);}\n")
            self.validate(self.check(), "io", dict(io=U))

    def negatives(self):
        for kind in ("bad", "empty", "manual", "flag"):
            self.prepare(kind)
            self.install({})
            initial = self.check()
            self.install(self.permits(initial))
            d = self.check(1 if F in self.expected.values() else 2)
            self.validate(d, kind)


def scalars(lab):
    # The original publicly shipped scalar controls, exercised with v0.8.
    previous = scalar.FLAGS[1]
    scalar.FLAGS[1] = "v0.8"
    manifest = lab.original
    provider = lab.provider / "src/lib.rs"
    price = lab.app / "src/pricing.rs"
    orig, text = provider.read_text(), price.read_text()
    grants = lab.grants()

    def state(name, nums, why=None):
        code, d = lab.call("check", "--no-suggestions")
        assert counts(d) == nums, (name, counts(d))
        reasons = sorted({x["reason"] for x in d["diagnostics"]})
        if why:
            assert why in reasons, (name, reasons)
        emit("scalar", state=name, counts=nums, status=d["status"], exit=code, reasons=reasons)

    untrusted, trusted = [3, 0, 1, 0], [3, 1, 0, 0]
    lab.install({})
    state("no_grant", untrusted)
    lab.install(grants)
    state("approved", trusted)
    st = provider.stat()
    provider.write_bytes(orig.replace("points / 100", "points / 101").encode())
    os.utime(provider, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert (st.st_size, st.st_mtime_ns) == (provider.stat().st_size, provider.stat().st_mtime_ns)
    state("same_size_mtime", untrusted)
    provider.write_bytes(orig.encode())
    state("restored", trusted)
    for name, old, new, why in [
        ("version", 'version = "1"', 'version = "2"', "UNAPPROVED"),
        ("source_revision", 'package_version = "1.0.0"', 'package_version = "1.0.1"', "IDENTITY"),
        ("target", f'target = "{lab.host}"', f'target = "{ARM}"', "TARGET"),
        ("expired", "expires = 1893456000", "expires = 1700000000", "EXPIRED"),
        ("writes", "writes = []", 'writes = ["device"]', "EFFECTS"),
        ("must_consume", "writes = []", 'writes = []\nmust_consume="token"', "EFFECTS"),
        ("arm", 'signature = "fn(u32)->u32"', 'signature = "fn(u64)->u64"', "SIGNATURE"),
        ("range", "min = 0\nmax = 4294967295", "min = 1\nmax = 4294967295", "PRECONDITION"),
    ]:
        assert manifest.count(old) == 1
        lab.manifest.write_bytes(manifest.replace(old, new).encode())
        lab.install(grants if name == "version" else lab.grants())
        state(name, untrusted, "BOUNDARY_"+why)
    lab.manifest.write_bytes(manifest.encode())
    lab.install(grants)
    state("approved_again", trusted)
    price.write_bytes(text.replace("rates::basis(amount)", "amount").encode())
    state("no_external_call", [4, 0, 0, 0])
    via = text + "\n" + ATTR + "pub fn via(x:u32)->u32 {quote(x)}\n"
    price.write_bytes(via.encode())
    state("transitive_missing_grant", [3, 1, 1, 0])
    lab.manifest.write_bytes(manifest.replace('roots = ["invoice_import::pricing::quote"]',
                                             'roots = ["invoice_import::pricing::quote", "invoice_import::pricing::via"]').encode())
    state("self_expansion", [3, 0, 2, 0])
    lab.install(lab.grants())
    state("transitive_granted", [3, 2, 0, 0])
    price.write_bytes((via + ATTR + "pub fn overflow(x:u32)->u32 {x+1}\n").encode())
    state("transitive_plus_overflow", [3, 2, 0, 1])
    lab.install({})
    state("revoked_plus_overflow", [3, 0, 2, 1])
    scalar.FLAGS[1] = previous


def main(mode):
    for name in (TARGETS if mode == "all" else [mode]):
        with tempfile.TemporaryDirectory() as base:
            t = GuardTrial(Path(base).resolve(), TARGETS[name])
            emit("start", target=t.triple)
            grants = t.chain()
            t.clients(grants)
            t.tamper(grants)
            t.revisions()
            t.negatives()
            t.conservative()
            if name == "host":
                scalars(t.lab)
            emit("complete", target=t.triple, guards=sorted(SPECS), scalar=19 if name == "host" else 0)


if __name__ == "__main__":
    main(sys.argv[1])
