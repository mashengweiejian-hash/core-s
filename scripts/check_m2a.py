"""Public M2a development cases, run by the installed CLI on all three hosts."""
from collections import Counter
from pathlib import Path
import tempfile

from e2e import Trial, require

SAFE = "#[core_contracts::contract(no_alloc,no_panic)]\n"
RESOURCE = """pub enum State { Open, Done }
#[core_contracts::contract(resource(state=phase,initial=Open,terminal(Done)))]
pub struct Ticket { phase: State }
#[core_contracts::contract(no_alloc,no_panic,must_consume(t))]
"""
PAY = "t.phase = State::Done;"
RUN = SAFE + "pub fn run()"
GO = "meter::run"


def provider(folder, package, value):
    (folder / "src").mkdir(parents=True)
    (folder / "Cargo.toml").write_text(
        f'[package]\nname="{package}"\nversion="0.0.0"\nedition="2021"\n'
        '[dependencies]\ncore-contracts={path="../../../crates/core-contracts"}\n')
    src = folder / "src/lib.rs"
    src.write_text("pub mod route { pub mod leaf {\n" + SAFE +
                   f"pub fn flag()->bool{{{value}}}\n" +
                   SAFE + "pub fn stamp()->u8{1}\npub fn raw(){}\n} }\n")
    return src


class Suite:
    def __init__(self, parent):
        t = self.trial = Trial(parent, "starter", "v0.3")
        self.count = Counter()
        self.current = parent
        self.first = provider(t.work / "alpha", "first-bank", "true")
        provider(t.work / "bravo", "other-bank", "false")
        manifest = t.work / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace("[dependencies]", """[dependencies]
left={path="alpha", package="first-bank"}
also={path="bravo", package="other-bank"}"""))
        t.cargo("generate-lockfile", "--offline")

    def case(self, name, source, code="PASS", *, reason=None, trace=(), fresh=False, rules="v0.3"):
        t = self.trial
        print(rules, name, code, flush=True)
        t.rules = rules
        t.src.write_bytes(source.encode())
        # No rustc rejection counts as a static finding.
        t.cargo("check", "--workspace", "--frozen")
        rc = {"PASS": 0, "UNKNOWN": 2}.get(code, 1)
        doc = t.core("check", "--stats", rc=rc)
        stats = doc.pop("cache")
        target = t.env["CARGO_TARGET_DIR"]
        if fresh:
            dest = self.current / ("cold-" + str(self.count["empty"]))
            require(not dest.exists(), "cold target existed")
            t.env["CARGO_TARGET_DIR"] = str(dest)
        try:
            cold = t.core("check", "--cold", rc=rc)
        finally:
            t.env["CARGO_TARGET_DIR"] = target
        require(cold == doc, f"{name} cold mismatch {cold} {doc}")
        issues = [d for d in doc["diagnostics"] if d["severity"] != "warning"]
        require(doc["status"] == ("REJECT" if rc == 1 else code), name)
        require(stats["published"] == (rc == 0), name)
        if rc:
            require(any(d["source"] == "core" and d["code"] == code
                        and (reason is None or d["reason"] == reason)
                        and all(s in " ".join(d["path"]) for s in trace)
                        for d in issues), f"{name}: {issues}")
        else:
            require(not issues and doc["coverage"]["roots"] >= 5, "missing root")
        self.count["empty"] += int(fresh)
        self.count[code if rules == "v0.3" else "legacy"] += 1
        return doc, stats

    def imports(self):
        case = self.case
        src = ("use left::route::{self as nav,leaf::{self,flag as selected,stamp}};\n" +
               RUN + "{if !selected(){panic!()} let _=leaf::stamp();let _=nav::leaf::flag();let _=stamp();}")
        for ver in ["v0.1", "v0.2"]:
            case("old-group", src, "UNKNOWN", reason="UNSUPPORTED_IMPORT", rules=ver)
        doc, _ = case("nested", src, fresh=True)
        t = self.trial
        calls = t.core("query", GO, "--snapshot", doc["snapshot"])["result"]["calls"]
        require(set(calls) == {"first_bank::route::leaf::flag", "first_bank::route::leaf::stamp"}, calls)
        require(GO in str(t.core("impact", calls[0])["result"]), "missing reverse edge")
        _, stats = case("warm", src)
        require(GO in stats["reused"], "no warm hit")
        case("same-leaf-new-package", src.replace("left", "also"), "PANIC",
             trace=(GO,), fresh=True)
        require(t.core("query", GO, "--snapshot", doc["snapshot"], rc=2)["status"] == "STALE", "stale")
        case("restore", src)
        before = self.first.read_text()
        self.first.write_text(before.replace("{true}", "{let _b=Box::new(1);true}"))
        case("allocation", src, "ALLOC", trace=(GO, "first_bank::route::leaf::flag",
                                               "::std::boxed::Box::new"), fresh=True)
        self.first.write_text(before)
        case("no-promise", "use left::route::leaf::{raw as selected};"+RUN+"{selected()}",
             "UNKNOWN", reason="MISSING_CONTRACT", trace=("first_bank::route::leaf::raw",))
        case("local-and-super", "mod util{"+SAFE+"pub fn a(){}"+SAFE+"pub fn b(){}}"
             "mod worker{use super::util::{a,b as c};"+SAFE+"pub fn both(){a();c()}}"
             "use worker::{both};"+RUN+"{both()}")
        case("module-self", "use std::{option::{self,Option as Maybe},result::{self as res}};"+
             SAFE+"pub fn run(x:Maybe<u8>)->res::Result<(),u8>{match x {"
             "option::Option::Some(_)=>Ok(()),option::Option::None=>Err(1)}}")
        case("absolute", "use ::left::route::{leaf::{flag,stamp}};"+RUN+"{if flag(){let _=stamp();}}")
        case("re-export", "pub use left::route::leaf::{flag};"+RUN+"{let _=flag();}",
             "UNKNOWN", reason="REEXPORT")
        glob = "// UTF-8 甲\nuse left::route::{leaf::{flag,*}};"+RUN+"{let _=flag();}"
        doc, _ = case("nested-glob", glob, "UNKNOWN", reason="UNSUPPORTED_IMPORT")
        span = next(d["span"] for d in doc["diagnostics"] if d["code"] == "UNKNOWN")
        require(glob.encode()[span["start"]:span["end"]] == b"*", "wrong leaf span")
        case("chain", "use left::route as x;use x::leaf::{flag};"+RUN+"{let _=flag();}",
             "UNKNOWN", reason="UNRESOLVED_CALL")
        case("renamed-shadow", "use left::route::leaf::{flag as Some};"+RUN+"{let _=Some();}",
             "UNKNOWN", reason="SHADOWED_IMPORT")
        case("nested-module", "use crate::{gate::{self as check,allow}};mod gate{"+SAFE+
             "pub fn allow(){}}"+RUN+"{allow();check::allow()}")
        case("std-heap", "use std::boxed::{Box as Heap};"+RUN+"{let _=Heap::new(2);}", "ALLOC")
        # Native name conflicts and privacy violations are controls, not L1 samples.
        for code, rc, text in [
            ("E0659", 2, "use left::route::leaf::*; use also::route::leaf::*;"+RUN+"{let _=flag();}"),
            ("E0252", 2, "use left::route::leaf::{flag};use also::route::leaf::{flag};"+RUN+"{}"),
            ("E0432", 1, "use left::route::leaf::{none_here};"+RUN+"{}"),
            ("E0603", 1, "mod hidden{fn f(){}} use hidden::{f};"+RUN+"{f()}"),
        ]:
            t.src.write_text(text)
            doc = t.core("check", rc=rc)
            require(doc["status"] == ("UNKNOWN" if rc == 2 else "REJECT")
                    and any(d["source"] == "rustc" and d["code"] == code for d in doc["diagnostics"]), code)
            self.count["rustc"] += 1

    def matching(self):
        case = self.case
        guarded = RESOURCE + """pub fn run(mut t:Ticket,x:std::result::Result<u8,u8>) {
            match x {
                Result::Ok(n) | core::result::Result::Err(n) if n > 0 && n < 10 => { PAY },
                Ok(n) | Err(n) if n >= 10 => { PAY return },
                Ok(_) | Err(_) => { PAY }
            }
        }"""
        good = guarded.replace("PAY", PAY)
        for ver in ["v0.1", "v0.2"]:
            case("legacy-guard", good.replace("std::result::Result", "Result"), "UNKNOWN",
                 reason="MATCH_GUARD", rules=ver)
        case("guards", good, fresh=True)
        case("false-fallback", good.replace("Err(_) => { "+PAY, "Err(_) => { "), "MUST_EXIT",
             trace=("arm 0=false", "arm 1=false", "arm 2"), fresh=True)
        case("early-return", good.replace(PAY+" return", "return"), "MUST_EXIT", trace=("return@",))
        option = (RESOURCE + "pub fn run(mut t:Ticket,x:Option<u8>,y:Option<u8>)->Option<u8>{"
                  "match x {std::option::Option::Some(v) if v!=0 => {PAY Some(y?)},"
                  "Option::Some(_) | Option::None=>{PAY None}}}")
        case("option-try", option.replace("PAY", PAY))
        case("option-try-leak", option.replace("PAY Some(y?)", "let z=y?;PAY Some(z)").replace("PAY", PAY),
             "MUST_EXIT", trace=("?@", "None"))
        result = (RESOURCE + "pub fn run(mut t:Ticket,x:Result<u8,u8>,y:Result<u8,u8>)->Result<u8,u8>{"
                  "match x {Result::Ok(_) => {PAY Ok(y?)}, Result::Err(n)=>{PAY return Err(n)}}}")
        case("result-try", result.replace("PAY", PAY))
        case("result-try-leak", result.replace("PAY Ok(y?)", "let z=y?;PAY Ok(z)").replace("PAY", PAY),
             "MUST_EXIT", trace=("?@", "Err"), fresh=True)
        case("qualified-alias", "use core::option::Option::{self as Opt,Some as Hit,None as Miss};"+
             SAFE+"pub fn run(x:Opt<u8>)->Opt<u8>{match x{Hit(k)=>Opt::Some(k),Miss=>Opt::None}}")
        case("enum-error", "mod faults{pub enum C{Network,Limit}} use faults::{C,C::{Network as Offline}};"+
             SAFE+"pub fn run(x:Result<u8,C>,y:Result<u8,faults::C>)->Result<u8,C>{"
             "match x{Result::Err(Offline)=>Err(C::Network),Err(e)=>Err(e),Ok(_)=>Ok(y?)}}")
        case("checked-option", SAFE+"pub fn run(x:Option<u8>)->Option<u8>{match x{"
             "Some(n) if n>0=>Some(n.checked_add(1)?),_=>None}}")
        case("once", RESOURCE+"pub fn run(mut t:Ticket){match {"+PAY+"true} {true if false=>panic!(),_=>{}}}")
        case("guard-scope", SAFE+"pub fn run(x:Option<u8>){let n=0u8;match x{Some(n) if n>0=>{},"
             "_=>{if n!=0{panic!()}}} if n!=0{panic!()}}")
        case("constraint", SAFE+"pub fn run(x:Option<u8>)->u8{match x{Some(n) if n==255=>0,"
             "Some(n)=>n+1,None=>0}}")
        case("overflow", SAFE+"pub fn run(x:Option<u8>)->u8{match x{Some(n) if n==254=>0,"
             "Some(n)=>n+1,None=>0}}", "PANIC", trace=("arm 0=false",))
        tag = ("mod api {pub enum Mode{A,B,C}} use api::{Mode, Mode::{A as Active,B as Idle}};"+
               RUN+"{match Mode::A {Active|api::Mode::C=>{},Idle=>panic!()}}")
        case("tags", tag)
        case("rebind-tags", tag.replace("A as Active,B as Idle", "B as Active,A as Idle"),
             "PANIC", trace=("arm 1",), fresh=True)
        case("bare-constant", "mod a{pub const A:u8=1;pub const B:u8=2;} use a::{A as K};"+
             RUN+"{match 2u8{K=>panic!(),_=>{}}}")
        case("rebind-constant", "mod a{pub const A:u8=1;pub const B:u8=2;} use a::{B as K};"+
             RUN+"{match 2u8{K=>panic!(),_=>{}}}", "PANIC", trace=("arm 0",), fresh=True)
        case("mutable-copy", SAFE+"pub fn run(x:Result<u8,u8>)->u8{match x{"
             "Ok(mut n)|Err(mut n) if n<255=>{n=n+1;n},_=>0}}")
        case("reassigned-copy", SAFE+"pub fn run(y:u8){if let Some(mut x)=y.checked_add(2){"
             "x=0;if x<=y{panic!()}}}", "PANIC", trace=("write",))
        case("bool-or", SAFE+"pub fn run(b:bool){match b{true|false if b=>{},false|true=>{}}}")
        case("const", "const K:u8=9;"+SAFE+"pub fn run(x:Option<u8>){match x{Some(K)=>panic!(),_=>{}}}",
             "PANIC")
        case("or-limit", SAFE+"pub fn run(n:u8){match n{"+'|'.join(map(str,range(17)))+
             "=>{},_=>{}}}", "UNKNOWN", reason="MATCH_LIMIT")
        for name, pat, why in [
            ("side-effect", "Some(_) if {panic!()}", "MATCH_GUARD"),
            ("short-call", "Some(n) if true || touch(n)", "MATCH_GUARD"),
            ("reference", "Some(ref mut n)", "MATCH_PATTERN"),
            ("complex", "Some(n @ 0..=9)", "MATCH_PATTERN"),
            ("skipped-pattern", "Some(ref n) if false", "MATCH_PATTERN"),
            ("move", "v @ Some(_)", "MATCH_PATTERN"),
        ]:
            case(name, "fn touch(n:u8)->bool{n>0}"+SAFE+"pub fn run(mut x:Option<u8>){match x{"+
                 pat+"=>{},_=>{}}}", "UNKNOWN", reason=why)
        case("resource-pattern", RESOURCE+"pub fn run(t:Ticket){match t{Ticket{..}=>{}}}",
             "UNKNOWN", reason="RESOURCE_PATTERN")
        case("coverage", SAFE+"pub fn run(x:Option<bool>){match x{Some(true)|Some(false)=>{},None=>{}}}",
             "UNKNOWN", reason="MATCH_DOMAIN")
        case("error-conversion", SAFE+"pub fn run(x:Option<u8>,y:Result<u8,u8>)->Result<u8,u16>{"
             "match x{Some(n) if n>1=>Ok(y?),_=>Ok(0)}}", "UNKNOWN", reason="ERROR_CONVERSION")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="core-m2a-") as folder:
        suite = Suite(Path(folder).resolve())
        suite.imports()
        suite.matching()
        print("M2a PASS", dict(suite.count), flush=True)
