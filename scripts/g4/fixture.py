"""One byte-identical subject for the compiler, editor, PR gate and local reader."""
import json
import os
from pathlib import Path
import shutil
from check_bare import Trial, invoke, ARM, X86
from check_guards import SCHEMA, EXPIRES
from .source import (HERE, CONFIG, TARGETS, NAME, PREFIX, BASE, ORIGIN, PINS, SOURCES,
                     adapters, manifest, input_digest, matrix, sha, encode)
from .freeze import reference

PUBLISHED = HERE.parents[1]/"docs"/"v0.8"
PINS_MATRIX = ("8b8666cadd576378c40c8015c1c410f2cf81d2593699cf38b1d8f52db53d3111",
               "82b817cd8c42563ad4b2e3b8dfc4a516494b3303d27d24ae30e2779e3d6bd1cc")
MANIFEST = "examples/console-queue/Cargo.toml"


def emit(case, **fields):
    print("G4-RECORD", encode(dict(case=case, **fields)).decode(), flush=True)


def frozen():
    assert all(sha((HERE/"tock"/n).read_bytes()) == h for n,h in PINS.items())
    pair = tuple((PUBLISHED/("capabilities."+e)).read_bytes() for e in ("json","md"))
    assert list(map(sha,pair)) == list(PINS_MATRIX) and pair == reference()
    return pair


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data.encode())


def project(d, target, case):
    assert d["rules"] == "v0.8" and d["platform"]["triple"] == target
    assert d["l2"]["executed"] is False and d["coverage"]["complete"]
    assert not d["cache"]["reused"]
    rows = []
    for sym,r in d["roots"].items():
        assert sym.startswith(PREFIX)
        name = sym[len(PREFIX):]
        grade = {"verified":"V","trusted_boundary":"T","violation":"F","unknown":"U"}[r["evidence"]]
        sites = r["boundaries"]
        assert all(s["guard"]["target"] == target for s in sites)
        ids = ",".join(sorted(s["id"] for s in sites)) or "-"
        diag = sorted(set(v["code"]+"/"+v["reason"] for v in r["reasons"]))
        why = "external-hardware" if grade=="T" else "-"
        if grade=="U":
            why = ("no-owner-grant" if diag == ["UNKNOWN/BOUNDARY_UNAPPROVED"]
                   else "opaque-operation" if diag == ["UNKNOWN/UNMODELED_ASM"] else "unclassified")
        rows.append(dict(id=f"{TARGETS[target]}.{case}.{name}", rules=d["rules"], target=target,
                         config=CONFIG, input_sha256=input_digest(case), grade=grade, boundary=ids,
                         diagnostic=",".join(diag) or "-", exit=d["strict_exit_code"], uncovered=why))
    return rows


class Queue(Trial):
    def __init__(self, base):
        super().__init__(base)
        # The frozen matrix and PR tree IDs include the 0.7.0 SDK manifests.
        # Restore only those manifests in the disposable copy. Both library
        # sources must still pass the CLI's historical SDK identity check.
        for name, digest in (
            ("core-contracts", "df1dee35c43504a7f61784bf3fe7b49178f569f3f05c7315ed392b1a301aa652"),
            ("core-spec", "919a253fa0a6bf9e24fbe1d2686aca51618c9726fc9cc0aa80d55ef3bc7c44ff"),
        ):
            path = self.repo / "crates" / name / "Cargo.toml"
            restored = path.read_bytes().replace(b'1.0.0"', b'0.7.0"')
            assert sha(restored) == digest
            path.write_bytes(restored)
        self.app = self.repo / "examples/console-queue"
        self.src = self.app / "src/lib.rs"
        self.manifest = self.app / "Cargo.toml"
        write(self.manifest,manifest())
        write(self.src,BASE)
        for key,body in adapters().items():
            write(self.app/key/"src/lib.rs",body)
            write(self.app/key/"Cargo.toml", f'[package]\nname="{key}"\nversion="0.7.0"\nedition="2021"\npublish=false\n')
        # v0.8 forbids RUSTC overrides. Keep stable discovery identical in
        # the CLI, the editor and both isolated diff sides.
        assert not self.env.get("RUSTC")
        self.env.update(RUSTUP_TOOLCHAIN="stable", RUSTUP_AUTO_INSTALL="0",
                        GIT_AUTHOR_DATE="2025-01-02T00:00:00Z", GIT_COMMITTER_DATE="2025-01-02T00:00:00Z")
        invoke(["cargo","generate-lockfile","--offline"], self.app,self.env)
        self.pins = {}
        self.docs = {}
        self.commits = {}
        self.sdk = self.repo/"crates/core-contracts/src/lib.rs"

    def upstream(self):
        # Compile the actual upstream queue for both triples. An independent
        # native test links only pure functions, never a Guard or hardware.
        folder = self.base/"reference"
        shutil.copytree(HERE/"tock",folder)
        decl = 'pub mod collections {pub mod queue;pub mod ring_buffer;}\n'
        (folder/"collections").mkdir()
        for f in ("queue.rs","ring_buffer.rs"):
            (folder/f).rename(folder/"collections"/f)
        write(folder/"lib.rs", "#![no_std]\n"+decl)
        for t in TARGETS:
            out = folder/(t+".rlib")
            invoke(["rustc","--edition=2021","--crate-name","tock_queue","--crate-type","rlib",
                    "--target",t,"lib.rs","-o",out],folder,self.env)
            emit("upstream",target=t,source=ORIGIN,files=PINS,rlib=sha(out.read_bytes()))
        pure = BASE.split("pub fn irq_enqueue")[0]
        pure = "\n".join(s for s in pure.splitlines() if not s.startswith(("#!", "#[core_contracts")))
        write(folder/"oracle.rs", decl+pure+"\n"+(HERE/"oracle.rs").read_text())
        exe = folder/("oracle.exe" if os.name=="nt" else "oracle")
        invoke(["rustc","--edition=2021","oracle.rs","-o",exe],folder,self.env)
        assert invoke([exe],folder,self.env).strip() == b"64"
        emit("oracle",states=64,executed_guards=0)

    def git(self,*args):
        return invoke(["git","-c","core.autocrlf=false","-c","user.name=Fixture",
                       "-c","user.email=fixture@example.invalid","-c","gc.auto=0",
                       "-c","maintenance.auto=false",*args],self.repo,self.env).decode().strip()

    def revisions(self):
        self.git("init","-q")
        self.git("add","Cargo.toml","crates","examples/console-queue")
        for k in ("saved","removed","locked","opaque","restore","same"):
            self.source(SOURCES.get(k,BASE))
            self.git("add","examples/console-queue/src/lib.rs")
            self.git("commit","--allow-empty","-qm",k)
            self.commits[k]=self.git("rev-parse","HEAD")
            assert len(self.commits[k])==40
        emit("revisions",ids=self.commits,inputs={k:sha(s.encode()) for k,s in SOURCES.items()})

    def build(self,target,cmd):
        payload=invoke(["cargo",cmd,"--frozen","--lib","--target",target,
                        "--message-format=json"],self.app,self.env)
        hashes={}
        for line in payload.splitlines():
            item=json.loads(line)
            if item["reason"]!="compiler-artifact":
                continue
            name=item["target"]["name"]
            if name not in (NAME,"spin","irq","core_contracts","core_spec"):
                continue
            cross=name in (NAME,"spin","irq")
            base=self.app/"target"
            if cross:
                base/=target
            ext=(".rmeta",) if cross and cmd=="check" else ((".dll",".so",".dylib") if name=="core_contracts" else (".rlib",))
            files=[Path(x) for x in item["filenames"] if x.endswith(ext)]
            assert files and all(x.is_relative_to(base/"debug") and x.stat().st_size for x in files)
            expected=(self.src if name==NAME else
                      (self.app/name if cross else self.repo/"crates"/name.replace("_","-"))/"src/lib.rs")
            assert Path(item["target"]["src_path"]).resolve()==expected.resolve()
            hashes[name]=sha(files[0].read_bytes())
        assert len(hashes)==5
        emit("compiled",target=target,command=cmd,artifacts=hashes)

    def cold(self,t):
        from subprocess import run
        args=[self.cli,"check","--cold","--stats","--no-suggestions","--rules","v0.8",
              "--json",*SCHEMA,"--target",t]
        r=run(args,cwd=self.app,env=self.env,capture_output=True,timeout=160)
        assert r.stdout and not r.stderr
        d=json.loads(r.stdout)
        if "roots" not in d:
            emit("blocked",target=t,status=d["status"],reasons=[x["reason"] for x in d["diagnostics"]])
        assert d["strict_exit_code"]==r.returncode and "roots" in d
        return d

    def review(self):
        # Test-owner simulation, only for the already pinned public variants.
        # The permission list is independent of proof grades or diagnostics.
        self.lab.install({},build={})
        for t,tag in TARGETS.items():
            for variant in ("saved","removed","locked","opaque"):
                self.source(SOURCES[variant])
                d=self.cold(t)
                for k,root in (("irq","irq_enqueue"),("spin","dequeue"),("spin","front")):
                    if root=="front" and variant!="locked":
                        continue
                    name=PREFIX+root
                    sites=d["roots"][name]["boundaries"]
                    if not sites:
                        emit("missing_site",name=root,reasons=[x["reason"] for x in d["diagnostics"]])
                    site,=sites
                    assert site["id"]==k+"-"+tag and site["guard"]["target"]==t
                    grant=self.pins.setdefault(site["id"],dict(display=True,generation=1,expires=EXPIRES,grants={}))
                    grant["grants"].setdefault(name,[]).append(site["digest"])
        self.source(BASE)
        self.lab.install(self.pins,build={})

    def rounds(self):
        files=frozen()
        spec=json.loads(files[0])
        for n in (1,2):
            result={}
            for t in TARGETS:
                for case,source in SOURCES.items():
                    self.lab.install({} if case=="denied" else self.pins,build={})
                    self.source(source)
                    assert self.src.read_bytes()==source.encode() and self.manifest.read_bytes()==manifest().encode()
                    d=self.cold(t)
                    for row in project(d,t,case):
                        assert row["id"] not in result
                        result[row["id"]]=row
                    if n==1:
                        self.docs[t,case]=d
                        c=d["coverage"]
                        emit("cold",target=t,variant=case,source=sha(source.encode()),snapshot=d["snapshot"],
                             graph=sha(encode(d["platform"]["graph"])),status=d["status"],exit=d["strict_exit_code"],
                             counts=[c[k] for k in "VTUF"],l2=d["l2"]["executed"])
                    else:
                        assert d["snapshot"]==self.docs[t,case]["snapshot"]
                self.lab.install(self.pins,build={})
            assert len(result)==len(spec)
            actual=[result[r["id"]] for r in spec]
            for ref,row in zip(spec,actual):
                if ref!=row:
                    emit("mismatch",id=ref["id"],diff={k:[ref[k],row[k]] for k in ref if ref[k]!=row[k]})
            assert matrix(actual)==files
            emit("matrix",iteration=n,rows=len(actual),digests=PINS_MATRIX)
        self.source(BASE)

    def controls(self):
        # Same provider and policy schema, distinct reviewed bodies. A live
        # ticket cannot substitute for a checked slot read or a fresh bound.
        read="let byte = q.ring[q.head];"
        update="q.head = (q.head + 1) & 7;"
        release="spin::unlock(&mut guard, lock, owner);"
        cases=[
            ("no_read",BASE.replace(read,"let byte = 1;"),"unknown","UNPAIRED_FIELD_WRITE"),
            ("wrong_field",BASE.replace(update,"q.tail = 0;"),"unknown","UNPAIRED_FIELD_WRITE"),
            ("out_of_range",BASE.replace(update,"q.head = 8;"),"unknown","UNPAIRED_FIELD_WRITE"),
            ("released",BASE.replace(release,"").replace(update,release+update),"unknown","UNPAIRED_FIELD_WRITE"),
            ("reuse",BASE.replace(update,update+" q.head = 0;"),"unknown","UNPAIRED_FIELD_WRITE"),
            ("bad_read",BASE.replace(read,"let byte = q.ring[q.tail];"),"violation","OUT_OF_BOUNDS"),
            ("fresh",BASE.replace(update,"q.head = 7;").replace("    byte\n}","    q.ring[q.head+1]\n}"),
             "violation","OUT_OF_BOUNDS"),
            ("renamed",BASE.replace("head","cursor").replace("ring:","slots:").replace("q.ring","q.slots"),
             "trusted_boundary",None)]
        from copy import deepcopy
        name=PREFIX+"dequeue"
        for t,tag in TARGETS.items():
            for case,body,grade,reason in cases:
                assert body!=BASE
                self.source(body)
                self.lab.install(self.pins,build={})
                root=self.cold(t)["roots"][name]
                assert root["evidence"]=="unknown"
                site,=root["boundaries"]
                grants=deepcopy(self.pins)
                grants["spin-"+tag]["grants"][name]=[site["digest"]]
                self.lab.install(grants,build={})
                r=self.cold(t)["roots"][name]
                emit("cursor_control",target=t,variant=case,grade=r["evidence"],
                     reasons=sorted({i["reason"] for i in r["reasons"]}))
                assert r["evidence"]==grade and (not reason or any(i["reason"]==reason for i in r["reasons"]))
        self.lab.install(self.pins,build={})
        self.source(BASE)
