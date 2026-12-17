"""Negative and binding controls. Runs only in replay.py's disposable copy."""

SCALE = "backend/src/scale.rs"
FRONT = "front/src/lib.rs"
BACK = "backend/src/lib.rs"
MARK = "#[core_contracts::contract(no_alloc)]\n"


def exercise(r):
    rows = []
    initial = {k: (r.demo / k).read_text() for k in (SCALE, FRONT, BACK)}
    base = initial[FRONT]
    safe = initial[SCALE]
    alloc = "*::std::boxed::Box::new(n)"

    def trial(name, exit_code, reason="", *, front=base, scale=safe, back=initial[BACK],
              args=(), cwd=None, expect_path=None):
        for f, data in ((SCALE, scale), (FRONT, front), (BACK, back)):
            if data != (r.demo / f).read_text():
                r.write(f, data)
        print("probe", name, flush=True)
        obj = r.core(exit_code, args=args, cwd=cwd)
        issues = [d for d in obj["diagnostics"] if d["severity"] != "warning"]
        assert not reason or any(reason in (d["code"], d["reason"]) or reason in d["message"]
                                 for d in issues), (name, obj)
        if expect_path:
            assert any(d["path"] == expect_path for d in issues), (name, obj)
        rows.append({"test": name, "exit": exit_code, "status": obj["status"],
                     "diagnostics": [[d["source"], d["code"], d["reason"]] for d in issues]})
        return obj

    trial("manifest-from-parent", 0, args=("--workspace", "--manifest-path", "demo/Cargo.toml"), cwd=r.work)
    trial("alternate definition and direct absolute call", 0,
          front=MARK + "pub fn update(n:u32)->u32 { let x:u32 = ::meter::scale::view(n); return x; }",
          scale=safe.replace("read", "view"))
    trial("module alias", 0, front="use meter::scale as m;\n" + MARK + "pub fn get(n:u32)->u32 { m::read(n) }")
    trial("same-module self, local inference", 0, scale=safe.replace("convert(n)", "self::convert(n)"))
    trial("unrelated same leaf with allocation", 0, front=base + "pub fn read(n:u32)->u32{" + alloc + "}")
    trial("same leaf, selected definition lacks promise", 2, "MISSING_CONTRACT",
          front=base + MARK + "pub fn read(n:u32)->u32{n}", scale=safe.replace(MARK, ""),
          expect_path=["units_front::sample", "units_backend::scale::read"])
    trial("same leaf, selected definition allocates", 1, "ALLOC",
          front=base + MARK + "pub fn read(n:u32)->u32{n}", scale=safe.replace("    n\n", "    " + alloc + "\n"),
          expect_path=["units_front::sample", "units_backend::scale::read",
                       "units_backend::scale::convert", "::std::boxed::Box::new"])
    nested = MARK + "pub fn sample(n:u32)->u32{ crate::slot::a(n) }\nmod slot {" + MARK
    trial("crate and super", 0,
          front=nested + "pub fn a(n:u32)->u32{ super::helper(n) }}\n" + MARK + "fn helper(n:u32)->u32{n}")
    trial("same-crate missing promise", 2, "MISSING_CONTRACT",
          front=nested + "pub fn a(n:u32)->u32{ super::helper(n) }}\nfn helper(n:u32)->u32{n}")
    trial("public reexport", 2, "REEXPORT", back="pub mod scale;\npub use scale::read;",
          front=base.replace("meter::scale", "meter"))
    trial("glob", 2, "UNSUPPORTED_IMPORT", front=base.replace("read as fetch", "*").replace("fetch(n)", "read(n)"))
    trial("ambiguous globs", 2, "E0659",
          front="mod a {pub fn f(){}} mod b {pub fn f(){}} use a::*; use b::*;\n" + MARK + "pub fn run(){f()}")
    trial("dependency shadowed by module", 2, "SHADOWED_NAME",
          front="mod meter {pub mod scale {pub fn read(n:u32)->u32{" + alloc + "}}}\n" + base)
    trial("block-wide late use", 2, "BLOCK_ITEM",
          front=MARK + "pub fn run(n:u32)->u32{ let k = f(n); use meter::scale::read as f; k }")
    trial("ambiguous import chain", 2, "UNSUPPORTED_IMPORT_CHAIN",
          front="use meter::scale as a; use a::read as b;\n" + MARK + "pub fn f(n:u32)->u32{b(n)}")
    trial("modeled wrapping_add", 0, scale=safe.replace("    n\n", "    n.wrapping_add(1)\n"))
    trial("unmodeled macro", 2, "UNSUPPORTED_EXPRESSION", scale=safe.replace("    n\n", "    vec![n][0]\n"))
    trial("unreachable allocation", 0,
          scale=safe.replace("    n\n", "    if false {" + alloc + "} else {n}\n"))
    trial("recursion", 2, "RECURSION", scale=safe.replace("    n\n", "    convert(n)\n"))
    trial("zero roots", 2, "NO_ROOTS", scale=safe.replace(MARK, ""), front=base.replace(MARK, ""))
    trial("missing no_panic at boundary", 2, "MISSING_CONTRACT", front=base.replace("no_alloc", "no_alloc, no_panic"))
    trial("unsupported cfg", 2, "UNSUPPORTED_ATTRIBUTE", front=base + "#[cfg(any())] fn hidden(){}")
    trial("supported feature selector", 0, args=("--all-features",))
    trial("bad argument", 3, "BAD_ARGUMENT", args=("--bad",))
    trial("bad manifest", 3, "CARGO_METADATA_OR_LOCK", args=("--manifest-path", "absent/Cargo.toml"))
    utf = trial("UTF-8 source span", 1, "ALLOC", scale="// 计量📦\n" + safe.replace("    n\n", "    " + alloc + "\n"))
    for d in utf["diagnostics"]:
        if d["code"] == "ALLOC":
            s = d["span"]
            assert (r.demo / s["file"]).read_bytes()[s["start"]:s["end"]] == alloc[1:].encode()
    pending = trial("pending L2", 0, front=base.replace("no_alloc", "no_alloc, ensures(on_ok, unchanged(n))"))
    assert len(pending["pending_l2"]) == 1 and "unchanged" in pending["pending_l2"][0]
    trial("bad clause", 1, "unknown clause", front=base.replace("no_alloc", "no_aloc"))
    trial("duplicate clause", 1, "duplicate", front=base.replace("no_alloc", "no_alloc, no_alloc"))
    trial("duplicate attribute", 1, "duplicate", front=base.replace(MARK, MARK + MARK))
    trial("borrowed consume", 1, "owned parameter",
          front="#[core_contracts::contract(must_consume(s))] pub fn take(s:&u32){}")
    trial("unknown postcondition argument", 1, "unknown parameter",
          front=base.replace("no_alloc", "no_alloc, ensures(on_err, unchanged(k))"))

    enum = "pub enum Phase { Held, Done }\n"
    attr = "#[core_contracts::contract(resource(state=phase,initial=Held,terminal(Done)))]\n"
    ticket = "pub struct Lease { phase:Phase }\n"
    trial("valid private declaration", 0, front=base + enum + attr + ticket)
    for vis in ("pub", "pub(crate)", "pub(self)"):
        trial("visibility " + vis, 1, "RESOURCE_PUBLIC", front=base + enum + attr + ticket.replace("phase:", vis + " phase:"))
    for derive in ["Clone", "Copy, Clone", "::std::clone::Clone"]:
        trial("derive " + derive, 1, "RESOURCE_COPY",
              front=base + "#[derive(Clone, Copy)]\n" + enum + attr + "#[derive(" + derive + ")]\n" + ticket)
    trial("derive before contract", 1, "RESOURCE_COPY",
          front=base + "#[derive(Clone)]\n" + enum + "#[derive(Clone)]\n" + attr + ticket)
    clone = "impl Clone for Lease {fn clone(&self)->Self{Self{phase:Phase::Held}}}"
    trial("manual Clone", 1, "RESOURCE_COPY", front=base + enum + attr + ticket + clone)
    trial("manual Clone alias", 1, "RESOURCE_COPY",
          front=base + enum + attr + ticket + "use std::clone::Clone as Twin;\n" + clone.replace("Clone", "Twin"))
    trial("manual Copy", 1, "RESOURCE_COPY",
          front=base + "#[derive(Copy, Clone)]" + enum + attr + ticket + clone + "impl Copy for Lease {}")

    hook = r.demo / "front/build.rs"
    hook.write_text('fn main(){panic!("must never execute")}')
    trial("build script blocked before check", 2, "UNSUPPORTED_BUILD_TARGET")
    hook.rename(r.work / "unused-build.rs")
    macro = r.work / "crates/core-contracts/src/lib.rs"
    old = macro.read_text()
    macro.write_text(old + "\n// changed implementation identity\n")
    trial("macro source drift", 2, "MACRO_CONTENT_MISMATCH")
    macro.write_text(old)
    trial("clean after drift", 0)
    manifest=r.demo/"front/Cargo.toml"
    original=manifest.read_text()
    manifest.write_text(original.replace("meter =", "new_meter ="))
    trial("renamed cargo dependency", 0, front=base.replace("meter::","new_meter::"))
    manifest.write_text(original)
    nested_file=r.demo/"backend/src/branch/mod.rs"
    nested_file.parent.mkdir()
    nested_file.write_text("pub mod leaf;")
    nested_file.with_name("leaf.rs").write_text(safe)
    trial("nested external modules", 0, back="pub mod branch;", front=base.replace("scale::","branch::leaf::"))
    trial("unpromised allocation stays unknown at boundary", 2, "MISSING_CONTRACT",
          scale=safe.replace(MARK, "").replace("    n\n", "    " + alloc + "\n"))
    trial("parenthesized reference", 1, "owned parameter",
          front="#[core_contracts::contract(must_consume(s))] pub fn take(s:(&u32)){}")
    trial("scalar resource state", 1, "expected named state type", front=base + attr + ticket.replace("Phase","bool"))
    trial("clean final", 0)
    print("Validated", len(rows), "boundary cases")
    return rows
