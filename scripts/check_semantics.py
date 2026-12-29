"""G2. Public synthetic libraries, independent oracles and one-site mutations."""
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile

from check_bare import ARM, X86, NO, ATTR, ROOT, Trial, sha
from check_guards import GuardTrial, GRADES, V, T, F, U, SPECS, SCHEMA, counts, proposal, provider

TARGETS = dict(arm=ARM, soft="aarch64-unknown-none-softfloat", x86=X86)
PINS = {
    "Linux": ("x86_64-unknown-linux-gnu.tar.gz",
              "88e0cc7d15a5ffbdc3bfaa64c0c678e9dda452223306a9699bc324b7c5a5fb6c",
              "62cb595b0a20c0ffb9977f95e72e1aa93aa33bdeb4835782c05d1a9d5d6518cb"),
    "Windows": ("x86_64-pc-windows-msvc.zip",
                "36d792bd431f096e0db4ee18edf8946072fbf048dd08b1bd439bcba60d2eafa5",
                "8f6202c4d77917c4f933ea58368fd70bc02b97ed3988afacc3f0187d873ba84c"),
}


def published(folder):
    # Only the digest-pinned binary is materialized. Never unpack archive paths.
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    suffix, archive, binary = PINS[os.environ["RUNNER_OS"]]
    repo = tomllib.loads((ROOT / "crates/cargo-core/Cargo.toml").read_text())["package"]["repository"]
    url = repo + "/releases/download/v0.8.0/cargo-core-v0.8.0-" + suffix
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read(64 << 20)
    assert hashlib.sha256(data).hexdigest() == archive
    if suffix.endswith(".zip"):
        exe = folder / "cargo-core.exe"
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entry, = [s for s in z.namelist() if Path(s).name == exe.name]
            exe.write_bytes(z.read(entry))
    else:
        exe = folder / "cargo-core"
        with tarfile.open(fileobj=io.BytesIO(data)) as z:
            member, = [m for m in z if m.isfile() and Path(m.name).name == exe.name]
            exe.write_bytes(z.extractfile(member).read())
    assert sha(exe) == binary
    exe.chmod(0o500)
    return exe


def diagnostics(rows):
    # Independent rustc jobs interleave. Preserve every warning and its
    # order within the emitting package, and the exact L1 diagnostic order.
    ordered, warnings = [], {}
    for a in rows:
        item = (a.get("symbol"), a["code"], a["reason"], a.get("span"), a.get("path"),
                a.get("severity"), a.get("level"), a.get("secondary"))
        if a.get("severity") == "warning" and a["reason"] == "COMPILER" and a.get("symbol"):
            warnings.setdefault(a["symbol"], []).append(item)
        else:
            ordered.append(item)
    return ordered, warnings


def check_comparator():
    a = dict(code="dead_code", symbol="left", reason="COMPILER", severity="warning")
    b = dict(a, symbol="right")
    c = dict(a, span={"start": 1})
    assert diagnostics([a, b, c]) == diagnostics([b, a, c])
    for changed in ([b, c, a], [a, b], [a, b, c, c], [a, b, dict(c, span=None)]):
        assert diagnostics([a, b, c]) != diagnostics(changed)
    f = dict(a, reason="OUT_OF_BOUNDS", severity="error")
    g = dict(f, symbol="right")
    assert diagnostics([f, g]) != diagnostics([g, f])


def facts(p, d):
    return (p.returncode, d.get("rules"), d["status"], d.get("coverage"),
            {k: (r["grade"], r["evidence"]) for k, r in d.get("roots", {}).items()},
            *diagnostics(d.get("diagnostics", [])))


class Gate:
    def __init__(self, target, old):
        self.target, self.old = target, old
        self.total = Counter()
        self.families = set()

    def emit(self, case, **row):
        print("G2-V10", json.dumps(dict(case=case, target=self.target, **row),
                                   separators=(",", ":"), sort_keys=True), flush=True)

    def check(self, t, label, flags=(), error=None):
        def run(*cmd):
            return subprocess.run(cmd, cwd=t.app, env=t.env, capture_output=True, timeout=180)

        def read(exe, rules):
            p = run(exe, "check", "--target", self.target, "--json", *SCHEMA, "--rules",
                    rules, "--no-suggestions", "--stats", "--cold", *flags)
            assert p.stdout and not p.stderr, (label, rules, p.returncode)
            doc = json.loads(p.stdout)
            assert p.returncode == doc["strict_exit_code"] and doc["rules"] == rules
            return p, doc

        p = run("cargo", "check", "--frozen", "--lib", "--target", self.target, *flags)
        if error:
            assert p.returncode and error.encode() in p.stderr, (label, error)
        else:
            if p.returncode:
                import re
                raise AssertionError((label, re.findall(r"E\d{4}", p.stderr.decode(errors="replace"))[:6]))
            self.total["compiled"] += 1
        _, d = read(t.cli, "v1.0")
        if self.old:
            now = facts(*read(t.cli, "v0.8"))
            prior = facts(*read(self.old, "v0.8"))
            fields = ("exit", "rules", "status", "coverage", "roots", "diagnostics", "warnings_by_package")
            # Retain order and multiplicity, including all paths and byte spans.
            if now != prior:
                changed = [k for k, x, y in zip(fields, now, prior) if x != y]
                def reasons(result):
                    return ([(a[0], a[1], a[2]) for a in result[-2]][:6],
                            {k: len(v) for k, v in result[-1].items()})
                raise AssertionError(("frozen drift", label, changed, reasons(now), reasons(prior)))
            evidence = json.dumps(prior, sort_keys=True, separators=(",", ":")).encode()
            self.emit("frozen", label=label, source=sha(t.src), manifest=sha(t.manifest),
                      fields=fields, status=prior[2], warnings={k: len(v) for k, v in prior[-1].items()},
                      digest=hashlib.sha256(evidence).hexdigest())
            self.total["compared"] += 1
        if error:
            assert not d.get("roots") and d["status"] not in ("PASS", "CONDITIONAL")
            self.emit("compiler", label=label, error=error, source=sha(t.src))
            self.total["invalid"] += 1
        return d

    def batch(self, t, stage, expected, flags=()):
        d = self.check(t, stage, flags)
        got = {k: r["evidence"] for k, r in d.get("roots", {}).items()}
        want = {"meter::" + k: v[1] for k, v in expected.items()}
        if got != want:
            bad = [(k, want.get(k), got.get(k)) for k in sorted(want.keys() | got.keys())
                   if want.get(k) != got.get(k)]
            raise AssertionError((stage, bad[:12], [(a.get("symbol"), a["reason"])
                                  for a in d["diagnostics"] if a["code"] == "UNKNOWN"][:8]))
        counts(d)
        p = d["platform"]
        assert (p["triple"], p["pointer_width"], p["overflow_checks"], p["panic"],
                p["endian"], d["l2"]["executed"]) == (self.target, 64, True, "abort", "little", False)
        source = t.src.read_bytes()
        for name, r in d["roots"].items():
            family, grade = expected[name.removeprefix("meter::")]
            self.families.add(family)
            assert r["grade"] == GRADES[grade]
            if grade == T:
                assert r["boundaries"] and all(s["guard"]["target"] == self.target
                                               and not s["reason"] for s in r["boundaries"])
            if grade == F:
                issue = next(a for a in d["diagnostics"] if a.get("symbol") == name and a["severity"] == "error")
                span = issue["span"]
                assert issue["level"] == "L1" and issue["path"] and span["file"].endswith("lib.rs")
                assert 0 <= span["start"] < span["end"] <= len(source)
                if family != "guards":
                    assert issue["code"] == "PANIC"
                    line = source[:span["start"]].rsplit(b"\n", 1)[-1]
                    assert ("fn " + name.split("::")[-1] + "(").encode() in line, (name, span)
                else:
                    assert (issue["code"], issue["reason"]) in {
                        ("MUST_EXIT", "GUARD_FORGOTTEN"), ("MUST_EXIT", "GUARD_UNRELEASED"),
                        ("MUST_REPEAT", "GUARD_ALREADY_RELEASED")
                    }
                self.emit("witness", stage=stage, root=name, family=family, source=sha(t.src),
                          **{k: issue[k] for k in ("span", "path", "code", "reason")})
            self.total[grade] += 1
        self.emit("batch", stage=stage, roots=got, counts=counts(d), features=flags,
                  source=sha(t.src), manifest=sha(t.manifest), snapshot=d["snapshot"])
        return d

    def reject(self, t, label, flags=()):
        d = self.check(t, label, flags)
        assert d["status"] == "UNKNOWN" and all(r["evidence"] == U for r in d.get("roots", {}).values())
        self.emit("blocked", label=label, reasons=[a["reason"] for a in d["diagnostics"]], source=sha(t.src))
        self.total["blocked"] += 1

    def paired(self, t, name, make, flags=()):
        original = None
        for phase, fault in (("clean", False), ("broken", True), ("restored", False)):
            src, want = make(fault)
            t.source(NO + src)
            if phase == "clean":
                original = (sha(t.src), want)
            elif phase == "restored":
                assert original == (sha(t.src), want)
            self.batch(t, name + "/" + phase, want, flags)


def values(fault, size):
    # Roots share a compilation unit, never a verdict. Each has one edited expression.
    out, want = [], {}
    def root(group, name, params, body, before, after):
        assert body.count(before) == 1
        if size != 2:
            name = "alternate_" + name
        want[name] = (group, F if fault else V)
        if fault:
            body = body.replace(before, after)
        out.append(ATTR + f"pub fn {name}({params})->u8 {{ {body} }}\n")

    for ty in ("u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "u128", "i128", "usize", "isize"):
        opposite = ("u" if ty.startswith("i") else "i") + ty[1:]
        root("cast", "via_" + ty, "x:u8",
             f"if x>1 {{return 0;}} [7u8;{size}][x as {ty} as {opposite} as usize]", "if x>1 {return 0;}", "")
    root("cast", "large", "x:u128", "if x!=u128::MAX {return 0;} if x as i128 == -1i128 {return 0;} "
         "[2u8;2][x as usize]", "== -1i128", "== 1i128")
    root("cast", "minimum", "x:i128", "if x!=i128::MIN {return 0;} [3u8;1][x as usize]",
         "i128::MIN", "i128::MAX")
    for word in ("usize", "isize"):
        root("cast", "byte_width_"+word, "n:usize",
             "if core::mem::size_of::<"+word+">()!=8 {return [1u8;1][n];} 0", "!=8", "!=4")
    root("cast", "low", "x:u16", "if x!=257 {return 0;} [1u8;2][x as u8 as usize]", "257", "511")
    root("cast", "negative", "x:i8", "if x!=0 {return 0;} [1u8;2][x as i64 as usize]", "x!=0", "x!= -1")
    root("cast", "wrap", "x:u16", "if x<255 || x>257 {return 0;} let y=x as u8;"
         "if y==255 {return 0;} [1u8;2][y as usize]", "if y==255 {return 0;}", "")
    for ty in ("u8", "usize"):
        root("cast", "bit_"+ty, "b:bool", f"[4u8;2][b as {ty} as usize]", ";2]", ";1]")
    root("cast", "sign_bit", "x:u8", "if x!=255 {return 0;} let y=x as i8 as i128 as isize;"
         "if y== -1 {return 0;} [1u8;2][x as usize]", "== -1", "== 1")
    trap = " {return [7u8;1][n];} 0"
    root("copy", "buffer", "a:&mut [u8;4],b:&[u8;2],n:usize", "a[0]=9; a[1..3].copy_from_slice(b);"
         "if a[1]!=b[0] || a[2]!=b[1] || a[0]!=9"+trap, "1..3", "1..4")
    root("copy", "variable", "n:usize", "if n>4 {return 0;} let mut a=[0u8;4];"
         "let b=[5u8;4];a[..n].copy_from_slice(&b[..n]);a[0]", "n>4", "n>5")
    for name, before, after, expect in [
        ("whole", "a.copy_from_slice(&b)", "a.copy_from_slice(&b[..2])", [5, 6, 7]),
        ("part", "a[1..3].copy_from_slice(&b[0..2])", "a[1..3].copy_from_slice(&b[2..4])", [1, 5, 6]),
        ("tail", "a[2..3].copy_from_slice(&b[2..3])", "a[3..4].copy_from_slice(&b[2..3])", [1, 2, 7]),
        ("empty", "a[3..3].copy_from_slice(&b[1..1])", "a[3..2].copy_from_slice(&b[1..1])", [1, 2, 3]),
        ("order", "a[1..2].copy_from_slice(&b[2..3])", "a[1..2].copy_from_slice(&b[0..1])", [5, 7, 7]),
    ]:
        prefix = "let mut a=[1u8,2u8,3u8]; let b=[5u8,6u8,7u8];"
        if name == "order":
            prefix += "a.copy_from_slice(&b);"
        check = " || ".join(f"a[{i}]!={v}u8" for i, v in enumerate(expect))
        root("copy", name, "n:usize", prefix + before + "; if " + check + trap, before, after)

    for ty, number, little in [("u16", "0x1234u16", [52, 18]), ("i16", "(-32767i16)", [1, 128])]:
        for order, other, pair in [("le", "be", little), ("be", "le", little[::-1])]:
            a, b = pair
            root("bytes", "encode_"+ty+order, "n:usize",
                 f"let z={number}.to_{order}_bytes(); if z[0]!={a}u8 || z[1]!={b}u8"+trap,
                 "to_"+order, "to_"+other)
            root("bytes", "decode_"+ty+order, "n:usize",
                 f"let z={ty}::from_{order}_bytes([{a}u8,{b}u8]); if z!={number}"+trap,
                 "from_"+order, "from_"+other)
    out.append("fn split(n:usize)->(u64,u8,usize){ (7u64,1u8,n) }\n")
    out.append("fn fetch(c:&mut u8)->(u64,u8,usize) { *c=*c+1u8; (8u64,1u8,0usize) }\n")
    root("pattern", "once", "c:&mut u8,n:usize", "*c=0; let (a,b,i)=fetch(c);"
         "if *c!=1 || a!=8 || b!=1 || i!=0"+trap, "*c!=1", "*c!=2")
    root("pattern", "tuple", "n:usize", "let (a,b,c)=split(n); if a!=7 || b!=1"+trap[:-1]+
         "[3u8;2][b as usize]", "b as usize", "c")
    root("pattern", "array", "x:u16", "if x>=256 {return 0;} let [lo,hi]=x.to_le_bytes();"
         "[9u8;1][hi as usize]", "[lo,hi]", "[hi,lo]")
    root("pattern", "wild", "x:u32", "if x>=256 {return 0;} let [_,h,_,_]=x.to_le_bytes(); h+1u8",
         "[_,h,_,_]", "[h,_,_,_]")
    for name, before, after, expect in [
        ("right", "0..3,1", "0..3,2", [1, 1, 2, 3]),
        ("left", "1..4,0", "1..5,0", [2, 3, 4, 4]),
        ("same", "1..3,1", "3..1,1", [1, 2, 3, 4]),
        ("vacant", "4..4,4", "4..4,5", [1, 2, 3, 4]),
        ("last", "0..1,3", "0..1,usize::MAX", [1, 2, 3, 1]),
    ]:
        check = " || ".join(f"a[{i}]!={v}u8" for i, v in enumerate(expect))
        root("slice", name, "n:usize", "let mut a=[1u8,2u8,3u8,4u8];a.copy_within("+before+");if "+
             check+trap, before, after)
    for name, region, item, hit in [("first", "", 1, True), ("end", "", 3, True), ("twins", "", 2, True),
                                    ("absent", "[1..3]", 3, False), ("none", "[2..2]", 2, False)]:
        test = f"a{region}.contains(&{item}u8)"
        body = "let a=[1u8,2u8,2u8,3u8]; if " + ("!" if hit else "") + test + " || a[1]!=2u8"+trap
        root("slice", name, "n:usize", body, test, "!" + test)
    return "".join(out), want

def methods(fault, ty, size):
    text = ""
    want = {}
    for owner in [ty, ty+"Peer"]:
        text += "pub struct "+owner+" { pos:usize, used:u8 }\nimpl "+owner+" {\n"
        text += "fn offset(&self)->usize {self.pos}\nfn limit(n:usize)->usize {n}\n"

        def method(label, params, body, safe, broken=""):
            nonlocal text
            assert body.count(safe) == 1
            if fault:
                body = body.replace(safe, broken)
            text += ATTR+f"pub fn {label}({params})->u8 {{ {body} }}\n"
            want[owner+"::"+label] = ("method", F if fault else V)

        bound = f"if self.pos>={size} {{return 0;}}"
        read = f"[7u8;{size}][self.pos]"
        text += ATTR+"pub fn new(n:u8)->Self {"+("" if fault else
                 "if n==255 {return Self{pos:0,used:0};}")+"Self{pos:0,used:n+1u8} }\n"
        want[owner+"::new"] = ("method", F if fault else V)
        method("peek", "&self", bound+read, bound)
        method("take", "self", bound+read, bound)
        method("next", "&mut self", "if self.used==255 {return 0;} self.used=self.used+1u8; self.used",
               "if self.used==255 {return 0;}")
        method("write", "&mut self,n:usize", bound+"self.pos=0;"+read, "self.pos=0;", "self.pos=n;")
        method("through", "&self", bound+read.replace("self.pos", "self.offset()"), bound)
        method("initial", "n:usize", "let i=Self::limit(n);if i>0 {return 0;} [3u8;1][i]",
               "if i>0 {return 0;}")
        text += "}\n"
    return text, want


def feature(g, t, owner):
    t.manifest.write_bytes(t.manifest.read_bytes() + b'\n[features]\nextra=[]\nproof=[]\nreview=["extra","proof"]\n')
    def build(fault):
        body = "self.cell=self.cell+1u8;self.cell"
        if not fault:
            body = "if self.cell==255 {return 0;} " + body
        text = ('pub struct '+owner+' { base:u8, #[cfg(feature="extra")] cell:u8 }\nimpl '+owner+
                ' {\n'+ATTR+'pub fn base(&self)->u8 {self.base}\n#[cfg(feature="extra")]\n'
                '#[cfg_attr(feature="proof",core_contracts::contract(no_alloc,no_panic))]\n'
                'pub fn step(&mut self)->u8 {'+body+'}\n}\n')
        return text, {owner+"::base": ("slice", V), owner+"::step": ("slice", F if fault else V)}
    off = {owner+"::base": ("slice", V)}
    t.source(NO + build(True)[0])
    for feature_set in ("", "extra", "proof"):
        g.batch(t, owner+"/off/"+feature_set, off, ("--features", feature_set) if feature_set else ())
    g.paired(t, owner+"/on", build, ("--features", "review"))
    g.batch(t, owner+"/off-again", off)
    src = NO + build(False)[0]
    t.source(src.replace("self.base", "self.cell"))
    g.check(t, owner+"/missing", error="E0609")
    t.source(src.replace('cfg(feature="extra")', 'cfg(all(feature="extra"))'))
    g.reject(t, owner+"/complex", ("--features", "review"))
    t.source(src)
    g.batch(t, owner+"/fixed", off)


def invalid(g, t):
    for name, args, out, body, error in [
        ("boolean", "x:u8", "bool", "x as bool", "E0054"),
        ("length", "x:u8", "u16", "u16::from_le_bytes([x])", "E0308"),
        ("arity", "x:u8", "u8", "let (a,b,c)=(x,x);a", "E0308"),
        ("pattern", "x:u8", "u8", "let [a,b]=[x];a", "E0527"),
    ]:
        shell = NO + ATTR + f"pub fn {name}({args})->{out} {{"
        good = {"boolean": "x!=0", "length": "u16::from_le_bytes([x,x])",
                "arity": "let (a,b,c)=(x,x,x);a", "pattern": "let [a,b]=[x,x];a"}[name]
        t.source(shell + body + "}\n")
        g.check(t, name, error=error)
        t.source(shell + good + "}\n")
        g.batch(t, name+"/fixed", {name: ("cast" if name == "boolean" else
                                         "bytes" if name == "length" else "pattern", V)})
    t.source(NO+"pub trait Read {fn read(&self)->u8;}\n"+ATTR+
             "pub fn dispatch(x:&dyn Read)->u8 {x.read()}\n")
    g.reject(t, "dynamic")
    t.source(NO+"pub struct Part(u8);\nimpl PartialEq for Part {fn eq(&self,_:&Self)->bool {true}}\n"+
             ATTR+"pub fn custom(x:u8)->bool {[Part(x)].contains(&Part(1))}\n")
    g.reject(t, "custom")


def guards(g, t, profile, owner):
    def build(fault):
        text = "pub struct "+owner+" { status:u8 }\nimpl "+owner+" {\n"
        want = {}
        helpers = ""
        for key, (ty, fields, _, _, start, end) in SPECS.items():
            params = ",".join(s+":u64" for s in fields.split(","))
            call = f"{key}::{start}({fields})"
            acquire = f"let Some(mut g)={call} else {{return false;}};"
            finish = f"{key}::{end}(&mut g,{fields});"
            helpers += f"fn take_{key}({params})->Option<{key}::{ty}> {{{call}}}\n"
            names = []
            def method(label, good, bad, state, ret="bool"):
                nonlocal text
                name = label+"_"+key
                names.append(owner+"::"+name)
                want[names[-1]] = ("guards", state if fault else T)
                text += ATTR+f"pub fn {name}(&self,{params})->{ret} {{"+(bad if fault else good)+"}\n"

            paid = acquire + finish + "true"
            if profile == "automatic":
                method("release", paid, acquire + finish + finish + "true", F)
                method("implicit", acquire+"true", acquire+"core::mem::forget(g);true", F)
                moved = acquire+"let mut h=g;"+finish.replace("&mut g", "&mut h")
                method("moved", moved+"true", moved+finish.replace("&mut g", "&mut h")+"true", F)
                early = acquire+"if self.status==0 {"
                method("early", early+"return false;} true", early+"core::mem::forget(g);return false;} true", F)
                fail = acquire.replace("return false", "return Err(1u8)")
                method("error", fail+"Err(2u8)", fail+"core::mem::forget(g);Err(2u8)", F, "Result<bool,u8>")
                for field in fields.split(","):
                    method("wrong_"+field, paid, acquire+finish.replace(","+field, ",0")+"true", U)
                if key == "irq":
                    nested = ("let Some(mut a)=irq::disable(cpu,context,0,saved) else {return false;};"
                              "let Some(b)=irq::disable(cpu,context,1,saved) else {return false;};")
                    method("order", nested+"true", nested+"irq::restore(&mut a,cpu,context,0,saved);true", U)
            else:
                method("debt", paid, acquire+"true", F)
            body = provider(key, profile).encode()
            if t.impl(key).read_bytes() != body:
                t.impl(key).write_bytes(body)
            t.rows[key] = proposal(key, g.target, names, profile)
        t.write()
        return text+"}\n"+helpers, want

    for phase, fault in (("clean", False), ("broken", True), ("restored", False)):
        name = owner+"/"+profile+"/"+phase
        src, want = build(fault)
        t.source(NO+src)
        if phase == "clean":
            original = sha(t.src)
        elif phase == "restored":
            assert original == sha(t.src)
        t.install({})
        denied = {k: ("guards", U) for k in want}
        pending = g.batch(t, name+"/pending", denied)
        t.install(t.permits(pending))
        g.batch(t, name, want)
        if phase == "restored":
            t.install({})
            g.batch(t, name+"/revoked", denied)
            if profile == "automatic":
                for ty, *rest in SPECS.values():
                    t.source(NO+src+"struct "+ty+";\n")
                    g.reject(t, owner+"/shadow/"+ty)
                t.source(NO+src)
                g.batch(t, name+"/unshadowed", denied)


def main():
    assert __debug__ and sys.argv[1] in (*TARGETS, "all")
    check_comparator()
    with tempfile.TemporaryDirectory() as folder:
        old = published(Path(folder)) if "--published" in sys.argv else None
        for mode, target in TARGETS.items():
            if sys.argv[1] not in (mode, "all"):
                continue
            g = Gate(target, old)
            for owner, size in [("Cursor", 2), ("Window", 3)]:
                with tempfile.TemporaryDirectory() as base:
                    t = Trial(Path(base))
                    g.paired(t, owner+"/values", lambda bad: values(bad, size))
                    g.paired(t, owner+"/methods", lambda bad: methods(bad, owner, size))
                    feature(g, t, owner)
                    if size == 2:
                        invalid(g, t)
                # These are three different provider implementations with the
                # same Cargo identity. Give each an isolated home, build and
                # receipt tree. Revocation/restoration still runs in place.
                for profile in ("automatic", "manual", "empty"):
                    with tempfile.TemporaryDirectory() as base:
                        t = GuardTrial(Path(base), target)
                        guards(g, t, profile, owner)
            assert len(g.families) == 7
            g.emit("complete", totals=g.total, families=sorted(g.families),
                   published=sha(old) if old else None, cli=sha(t.cli))


if __name__ == "__main__":
    main()
