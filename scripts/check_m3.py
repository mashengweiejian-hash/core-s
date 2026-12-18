"""Public M3 cases. Handwritten expected edits, separately compiled and checked."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from check_m2a import SAFE, RESOURCE, PAY, Suite, GO
from e2e import ROOT, Trial, require

VIEW = ["--schema", "core.agent.v2"]
CHECK = ["check", *VIEW, "--stats"]
RULES = ["no_alloc", "no_panic"]
POLICY = dict(symbols=["meter::run", "meter::safe"], paths=["crate::safe"],
              bindings=["x"], terminals=[], numeric_actions=False)
AGENT = ROOT / "skills/core-rust/scripts/agent.py"
OLD = "fn old(x:u8)->u8{let _=Box::new(x);x}\n"
HEAP = OLD + SAFE + "pub fn run(x:u8)->u8{old(x)}\n"
GOOD = SAFE + "pub fn safe(x:u8)->u8{x}\n"
ADD = "fn inc(x:u8)->u8{x+1}\n"
SUM = ADD + SAFE + "pub fn run(x:u8)->Option<u8>{Some(inc(x))}\n"
CHECKED = SAFE + "pub fn next(x:u8)->Option<u8>{x.checked_add(1)}\n"
OPEN = RESOURCE + "pub fn pay(mut t:Ticket){" + PAY + "}\n"
LEAK = SAFE + "pub fn run(t:Ticket){}"
STATS = []


def relation(*names, source="meter::old", propagate=False):
    return "\n".join(f'[[workspace.metadata.core.replacements]]\nfrom="{source}"\nto="{name}"\n'
                     f'propagate={str(propagate).lower()}\n' for name in names)


def insert(symbol="meter::pay", args=("t",), state="UNVERIFIED"):
    return dict(symbol=symbol, call_path="crate::"+symbol.split("::")[-1], arguments=list(args),
                kind="insert", guarantees=RULES+["must_consume"], consumes=["t"],
                establishes=[dict(resource="t", terminal="Done")], behavior=state)


def replace(symbol="meter::safe", path="crate::safe", args=("x",), prop=False, state="UNVERIFIED"):
    return dict(symbol=symbol, call_path=path, arguments=list(args), propagate=prop,
                kind="replace", guarantees=RULES, behavior=state)


def verdict(j):
    return [j["status"], j["coverage"], j["pending_l2"],
            [{k: d[k] for k in ("code", "symbol", "span", "path", "severity", "reason")}
             for d in j["diagnostics"] if d["severity"] != "warning"]]


def digest(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


class Cases:
    def __init__(self, folder, adapter=False):
        self.folder = folder
        self.t = Trial(folder, "starter", "v0.3") if adapter else Suite(folder).trial
        self.manifest = self.t.work / "Cargo.toml"
        self.toml = self.manifest.read_text()
        if not adapter:
            self.toml = self.toml.split("[[test]]")[0]
            shutil.rmtree(self.t.work / "tests")
        self.toml += "\n"
        self.t.src.write_text(SAFE+"pub fn run(){}")
        self.manifest.write_text(self.toml)
        self.t.cargo("generate-lockfile", "--offline")

    def setup(self, source, meta):
        self.manifest.write_bytes((self.toml + meta).encode())
        self.t.src.write_bytes(source.encode())

    def issue(self, name, source, meta, code, expected, *, scope=GO, status="complete",
              flags=(), cold=False, site=None, ce=0, apply=True):
        t = self.t
        self.setup(source, meta)
        t.cargo("check", "--frozen", "--workspace")
        initial = digest(t.work)
        off = t.core(*CHECK, "--no-suggestions", rc=1)
        j = t.core(*CHECK, *flags, rc=1)
        require(verdict(off) == verdict(j) and off["snapshot"] == j["snapshot"], name)
        require(off["cache"]["advice"]["cargo_checks"] == 0, off)
        if cold:
            other = t.core(*CHECK, *flags, "--cold", rc=1)
            other.pop("cache")
            require({k: v for k, v in j.items() if k != "cache"} == other, name+" cold")
        require(initial == digest(t.work) and not list(t.work.parent.glob(".core-preview-*")), name)
        require(not list(Path(t.env["CARGO_TARGET_DIR"]).rglob("ce_*.json")), name)
        require(j["schema"] == "core.agent.v2" and not j["cache"]["published"], name)
        err = next(x for x in j["diagnostics"] if x["symbol"] == scope and x["code"] == code)
        cost = j["cache"]["advice"]
        require(err["operations_status"] == status and err["available_operations"] == expected,
                (name, err, cost))
        require(cost["counterexamples"] == ce, (name, cost))
        if site:
            data = source.encode()
            a = err["site"]
            require(a["scope"] == scope and Path(a["file"]).as_posix() == "src/lib.rs", a)
            require(data[a["start"]:a["end"]].decode() == site, (name, a))
        # An independent application uses only the documented public edit fields.
        if apply:
            for op in expected:
                self.apply(name, source, err["site"], op, scope, j["coverage"]["roots"])
        print(name, code, status, len(expected), cost, flush=True)
        STATS.append(dict(name=name, code=code, expected=expected, cost=cost,
                          original=j, disabled=off, cold=cold))
        return j

    def apply(self, name, src, site, op, scope, roots):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            work = folder / "examples" / self.t.work.name
            shutil.copytree(self.t.work, work)
            shutil.copytree(self.folder / "crates", folder / "crates")
            body = src.encode()
            a = site["start"]
            b = site.get("end", a)
            text = op["call_path"] + "(" + ",".join(op["arguments"]) + ")"
            if op["kind"] == "insert":
                text += ";"
            elif op["propagate"]:
                text += "?"
            (work / "src/lib.rs").write_bytes(body[:a]+text.encode()+body[b:])
            env = dict(self.t.env, CARGO_TARGET_DIR=str(self.folder / "independent"))
            args = ["cargo", "core", "check", "--rules", "v0.3", "--json", "--cold"]
            out = json.loads(subprocess.check_output(args, cwd=work, env=env))
            require(out["status"] == "PASS" and out["coverage"]["roots"] == roots, name)
            if op["behavior"] == "BOUNDED_PASS":
                cmd = ["cargo", "core", "verify", scope, "--rules", "v0.3", "--seed", "7", "--json"]
                proof = json.loads(subprocess.check_output(cmd, cwd=work, env=env))
                require(proof["status"] == "BOUNDED_PASS", name)


def business(c):
    t = c.t
    prefix = t.original.split("    if amount")[0]
    head = "(meter:&mut Meter, amount:u8)->Result<(),u8>"
    old = "fn legacy"+head+"{let _=Box::new(amount);Ok(())}\n"
    ok = "meter.remaining=meter.remaining.checked_sub(amount).ok_or(1u8)?;Ok(())"
    # This repair is correct on every success. Only an Err after an early
    # write violates unchanged(meter), unlike "wrong" which returns code 2.
    bad = ("let saved=meter.remaining;meter.remaining=amount;"
           "meter.remaining=saved.checked_sub(amount).ok_or(1u8)?;Ok(())")
    defs = "".join(SAFE+"pub fn "+name+head+"{"+body+"}\n"
                   for name, body in [("good", ok), ("partial", bad), ("wrong", ok.replace("1u8", "2u8"))])
    src = prefix+"    legacy(meter,amount)\n}\n"+old+defs
    meta = relation("meter::good", "meter::partial", "meter::wrong", source="meter::legacy")
    op = replace("meter::good", "crate::good", ("meter", "amount"), state="BOUNDED_PASS")
    c.issue("business-replace", src, meta, "ALLOC", [op], scope="meter::spend",
            site="legacy(meter,amount)", ce=2)
    require(STATS[-1]["cost"]["failures"] == {"contract": 1, "return_code": 1}, STATS[-1]["cost"])
    panic = src.replace("let _=Box::new(amount);", "let _=meter.remaining-amount;")
    c.issue("business-panic", panic, relation("meter::good", "meter::wrong", source="meter::legacy"),
            "PANIC", [op], scope="meter::spend", site="legacy(meter,amount)", ce=1)
    require(STATS[-1]["cost"]["failures"] == {"return_code": 1}, STATS[-1]["cost"])
    ticket = "let t=Ticket{phase:State::Open};return Ok(());"
    src = t.original.replace("Ok(())", ticket) + "\n" + OPEN
    src += SAFE.replace("no_panic", "no_panic,must_consume(t)") + (
        "pub fn twice(mut t:Ticket,meter:&mut Meter,amount:u8){"
        "if amount<=meter.remaining {meter.remaining=meter.remaining-amount;}" + PAY + "}")
    c.issue("business-insert", src, "", "MUST_EXIT", [insert(state="BOUNDED_PASS")],
            scope="meter::spend", ce=1)
    require(STATS[-1]["cost"]["failures"] == {"observation": 1}, STATS[-1]["cost"])


def paths(c):
    allow = relation("meter::safe")
    src = HEAP + GOOD
    t = c.t
    example = c.issue("heap", src, allow, "ALLOC", [replace()], site="old(x)", cold=True)
    old = t.core("check", rc=1)
    require(old["schema"] == "core.agent.v1" and verdict(old) == verdict(example), old)
    require(all("available_operations" not in d for d in old["diagnostics"]), old)
    blocked = t.core("check", *VIEW, "--rules", "v0.2", rc=3)
    require(blocked["status"] == "ERROR", blocked)
    c.issue("purpose-removed", src, "", "ALLOC", [], cold=True)
    stale = t.core("check", *VIEW, "--snapshot", example["snapshot"], rc=2)
    require(stale["status"] == "STALE" and "available_operations" not in str(stale), stale)
    c.issue("private", HEAP + GOOD.replace("pub fn", "fn"), allow, "ALLOC", [])
    c.issue("ancestor", HEAP+"mod retired{"+GOOD+"}", relation("meter::retired::safe"), "ALLOC", [])
    c.issue("forbidden", src, allow, "ALLOC", [], flags=["--allow-operation", "meter::other"])
    c.issue("withdrawn", HEAP + GOOD.replace(SAFE, ""), allow, "ALLOC", [])
    c.issue("weaken", HEAP + GOOD.replace(",no_panic", ""), allow, "ALLOC", [])
    c.issue("no-heap-site", SAFE+"pub fn run(x:u8){let _=Box::new(x);}", allow, "ALLOC", [])
    c.issue("no-panic-site", SAFE+"pub fn run(x:u8)->u8{x+1}", allow, "PANIC", [])
    c.issue("duplicate", OLD.replace("old(x:u8)", "old(x:u8,_y:u8)") +
            SAFE+"pub fn run(x:u8)->u8{old(x,x)}"+GOOD.replace("(x:u8)", "(x:u8,_y:u8)"),
            allow, "ALLOC", [])
    for tag, expr in [("wrapping", "x.wrapping_add(1)"), ("constant", "0"),
                      ("swallow", "x.checked_add(1).unwrap_or(0)")]:
        c.issue(tag, HEAP + GOOD.replace("{x}", "{"+expr+"}"), allow, "ALLOC", [])
    c.issue("arguments", src.replace("old(x)", "old(x.wrapping_add(1))"), allow, "ALLOC", [])
    c.issue("ownership", src.replace("safe(x:u8)", "safe(x:&u8)").replace("{x}", "{*x}"),
            allow, "ALLOC", [])
    # The same basename in two Cargo dependencies does not imply substitutability.
    for dep in ["alpha", "bravo"]:
        src_path = t.work / dep / "src/lib.rs"
        src_path.write_text(src_path.read_text()+GOOD)
    multi = OLD.replace("old(x:u8)", "old(x:u8,y:u8)").replace("Box::new(x)", "Box::new(y)")
    one = t.work / "alpha/src/lib.rs"
    one.write_text(one.read_text()+SAFE+"pub fn ordered(x:u8,_y:u8)->u8{x}")
    src2 = multi+SAFE+"pub fn run(x:u8,y:u8)->u8{old(y, /* preserve */ x)}"
    c.issue("alias-ordered", src2, relation("first_bank::ordered"), "ALLOC",
            [replace("first_bank::ordered", "::left::ordered", ("y", "x"))],
            site="old(y, /* preserve */ x)", cold=True)
    c.issue("other-purpose", src, relation("other_bank::safe", source="first_bank::old"),
            "ALLOC", [])
    c.issue("selected-package", src, relation("first_bank::safe"), "ALLOC",
            [replace("first_bank::safe", "::left::safe")])
    # The context still violates no_panic after the allocation has gone.
    c.issue("next-violation", src.replace("{old(x)}", "{old(x)+1}"), allow, "ALLOC", [])
    c.issue("cap", src, allow, "ALLOC", [], status="incomplete", flags=["--preview-limit", "0"])
    c.issue("deadline", src, allow, "ALLOC", [], status="incomplete", flags=["--preview-timeout-ms", "0"])
    c.issue("invalid-metadata", src, allow+'requires="x != 0"\n', "ALLOC", [], status="incomplete")
    # Tag '?' edits separately. The checked producer must have a legal residual exit.
    inc = relation("meter::next", source="meter::inc", propagate=True)
    c.issue("propagate", SUM+CHECKED, inc, "PANIC",
            [replace("meter::next", "crate::next", prop=True)], site="inc(x)", cold=True)
    c.issue("wrong-return", SUM.replace("Option<u8>{Some(inc(x))}", "u8{inc(x)}")+CHECKED,
            inc, "PANIC", [])
    c.issue("no-residual-grant", SUM+CHECKED, relation("meter::next", source="meter::inc"),
            "PANIC", [])
    fallible = "fn inc(x:u8)->Option<u8>{Some(x+1)}"+SAFE+"pub fn run(x:u8)->Option<u8>{inc(x)}"
    plain = relation("meter::next", source="meter::inc")
    c.issue("silent-success", fallible+CHECKED.replace("x.checked_add(1)", "Some(x)"), plain,
            "PANIC", [])
    c.issue("same-option", fallible+CHECKED, plain, "PANIC",
            [replace("meter::next", "crate::next")], site="inc(x)")
    c.issue("lost-residual", fallible.replace("{inc(x)}", "{Some(inc(x).unwrap_or(0))}")+CHECKED,
            plain, "PANIC", [])
    live = OPEN + SAFE + "pub fn run(t:Ticket,x:u8)->Option<u8>{let v=inc(x);pay(t);Some(v)}"
    c.issue("would-leak-on-try", live+ADD+CHECKED, inc, "PANIC", [])
    # A real Result conversion with the caller's existing error type.
    result = SUM.replace("Option<u8>{Some", "Result<u8,u8>{Ok")
    fallible_result = CHECKED.replace("Option<u8>", "Result<u8,u8>").replace(
        "x.checked_add(1)", "x.checked_add(1).ok_or(1u8)")
    c.issue("propagate-result", result+fallible_result, inc, "PANIC",
            [replace("meter::next", "crate::next", prop=True)], site="inc(x)")
    c.issue("insert", OPEN+LEAK, "", "MUST_EXIT", [insert()], cold=True)
    default = OPEN.replace("mut t:Ticket", "mut t:Ticket,n:u8").replace(
        PAY, "let _=n.wrapping_add(1);" + PAY)
    c.issue("insert-wrap", default+LEAK.replace("(t:Ticket)", "(t:Ticket,n:u8)"), "", "MUST_EXIT", [])
    c.issue("insert-private", OPEN.replace("pub fn pay", "fn pay")+LEAK, "", "MUST_EXIT", [])
    c.issue("insert-needs-argument", OPEN.replace("t:Ticket", "t:Ticket,_n:u8")+LEAK, "",
            "MUST_EXIT", [])
    c.issue("insert-policy", OPEN+LEAK, "", "MUST_EXIT", [], flags=["--allow-operation", "meter::none"])


def conditions(c):
    meta = relation("meter::safe") + "nonzero=[0]\n"
    guarded = HEAP.replace("{old(x)}", "{if x==0{return x}old(x)}")+GOOD
    c.issue("precondition-proven", guarded, meta, "ALLOC", [dict(replace(), nonzero=[0])])
    # The allocation only occurs for x != 0. Substitution would also reach x == 0.
    sometimes = HEAP.replace("let _=Box::new(x);", "if x>0{let _=Box::new(x);}")+GOOD
    c.issue("all-call-paths", sometimes, meta, "ALLOC", [])
    c.issue("ambiguous-relation", HEAP+GOOD, meta+relation("meter::safe"), "ALLOC", [],
            status="incomplete")
    c.issue("candidate-fails", HEAP+GOOD.replace("{x}", "{x+1}"), relation("meter::safe"), "ALLOC", [])
    c.issue("two-choices", HEAP+GOOD+GOOD.replace("safe", "alt"), relation("meter::safe", "meter::alt"),
            "ALLOC", [replace("meter::alt", "crate::alt"), replace()])
    # Ordinary Rust rejects use after move before any L1 operation can be issued.
    t = c.t
    moved = OPEN + SAFE + "pub fn run(t:Ticket){pay(t);pay(t);}"
    c.setup(moved, meta)
    j = t.core(*CHECK, rc=1)
    require(any(d["code"] == "E0382" for d in j["diagnostics"]), j)
    require("available_operations" not in str(j) and j["cache"]["advice"]["attempts"] == 0, j)
    print("moved argument E0382 before preview", flush=True)


def observe(c):
    t = c.t
    ext = ".exe" if os.name == "nt" else ""
    observer, log = c.folder / ("observe"+ext), c.folder / "cargo.txt"
    subprocess.run(["rustc", "--edition", "2021", "-o", observer, ROOT / "scripts/m3/observe.rs"], check=True)
    env = dict(t.env, CARGO=str(observer), AUDIT_FILE=str(log), AUDIT_CARGO=shutil.which("cargo"))
    def run(flags, rc, edit=False):
        log.write_text("")
        out = subprocess.run(["cargo-core", "core", *CHECK, "--rules", "v0.3", "--json", *flags],
                             cwd=t.work, env=dict(env, AUDIT_CHANGE=str(t.src)) if edit else env,
                             capture_output=True, timeout=180)
        require(out.returncode == rc, out.stdout[-600:])
        return json.loads(out.stdout), log.read_text().splitlines()
    c.setup(SAFE+"pub fn run(x:u8)->u8{x}", "")
    for flags in (["--cold"], []):
        off, x = run(flags+["--no-suggestions"], 0)
        on, y = run(flags, 0)
        require(verdict(off) == verdict(on) and x == y == ["check false"], (x, y))
        require(on["cache"]["advice"]["cargo_checks"] == 0, on)
    c.setup(HEAP+GOOD, relation("meter::safe"))
    off, x = run(["--no-suggestions"], 1)
    on, y = run([], 1)
    require(verdict(off) == verdict(on) and x == ["check false"] and y == x+["check true"], (x, y))
    stale, z = run([], 2, True)
    require(z == y and stale["status"] == "STALE" and "available_operations" not in str(stale), stale)
    print("independent Cargo observer PASS cold/warm +0, ALLOC +1, concurrent edit STALE", flush=True)


def privacy(c):
    t = c.t
    sys.path.insert(0, str(AGENT.parent))
    import agent
    config = c.folder / "policy.json"
    config.write_text(json.dumps(POLICY))
    rules = agent.policy(config)
    grant = ["--operation-policy", json.dumps(POLICY)]
    projections = {}
    for secret in ("private_heron", "private_oyster"):
        # Different source length, symbol, warning, internal order and hidden set size.
        many = 2 if secret.endswith("heron") else 10
        estate = "".join(GOOD.replace("safe", secret+str(n)) for n in range(many))
        names = ["meter::"+secret+str(n) for n in range(many)]
        if many == 2:
            names.reverse()
        src = (HEAP.replace("old", secret) + GOOD + estate + f"fn {secret}_warning(){{}}")
        meta = relation(*names, "meter::safe", source="meter::"+secret)
        for label, source, relation_text, flags in [
                ("offered", src, meta, []),
                ("empty", src, relation(*names, source="meter::"+secret), []),
                ("budget", src, meta, ["--preview-limit", "0"]),
                ("rustc", src+f"fn fail(){{{secret}_missing()}}", meta, [])]:
            c.setup(source, relation_text)
            j = t.core(*CHECK, *grant, *flags, rc=1)
            require(secret in str(j) and "cache" in j, label)
            out = agent.project(j, rules)
            if label == "offered":
                env = dict(t.env, CORE_PUBLIC_POLICY=str(config), CORE_AGENT_SCHEMA=VIEW[1])
                proc = subprocess.run([sys.executable, "-B", AGENT, "check"], cwd=t.work, env=env,
                                      capture_output=True, timeout=200)
                require(proc.returncode == 1 and not proc.stderr and json.loads(proc.stdout) == out, proc.stdout)
                require(out["diagnostics"][0]["available_operations"] == [replace()], out)
            if label == "budget":
                require(out["diagnostics"][0]["operations_status"] == "incomplete", out)
            if label == "empty":
                require(out["diagnostics"][0]["available_operations"] == []
                        and j["cache"]["advice"]["attempts"] == 0, out)
            out.pop("snapshot")
            data = json.dumps(out, ensure_ascii=True)
            require(all(k not in data for k in [secret, "warning", "src/", "cache", "span", "stats"]), data)
            require(projections.setdefault(label, data) == data, data)
    print("public v2 equal in 4 pairs (including broker, 2 vs 10 hidden alternatives)", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path)
    opts = parser.parse_args()
    for group in [paths, conditions, observe, privacy, business]:
        with tempfile.TemporaryDirectory() as tmp:
            group(Cases(Path(tmp).resolve(), group == business))
    if opts.evidence:
        with opts.evidence.open("x", encoding="utf8") as output:
            json.dump(STATS, output, indent=2)
    print("M3 PASS", len(STATS), "effect/obligation cases",
          sum(len(i["expected"]) for i in STATS), "independently applied",
          sum(i["cost"]["counterexamples"] for i in STATS), "L2 exclusions", flush=True)


if __name__ == "__main__":
    main()
