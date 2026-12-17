"""Black-box acceptance, independent of all Rust implementation modules."""
from setting import LEGACY, RULES
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "spec/check.schema.json").read_text())
ORACLE = json.loads((ROOT / "spec/oracle.json").read_text())
SCALE = "backend/src/scale.rs"
FRONT = "front/src/lib.rs"


def validate(value, shape):
    if not LEGACY and isinstance(value,dict) and value.get("code")=="MUST_EXIT":
        value=value.copy()
        assert value.pop("operations_status") in ("complete","unavailable")
        assert value.pop("edit_policy")=="public_operations_only"
        ops=value.pop("available_operations")
        assert type(ops)==list
        for op in ops:
            assert set(op)=={"symbol","call_path","arguments","consumes","establishes"}
        if "site" in value:
            assert set(value.pop("site"))=={"file","scope","kind","start"}
            assert set(value.pop("resource"))=={"type","binding"}

    # Covers every assertion keyword used by our locked schema.
    assert not set(shape) - {"type", "enum", "const", "properties", "required",
                            "additionalProperties", "items", "minimum", "$schema"}
    if "enum" in shape:
        assert value in shape["enum"], value
    if "const" in shape:
        assert value == shape["const"]
    kind = shape.get("type")
    if kind == "object":
        assert isinstance(value, dict)
        assert set(shape["required"]) <= set(value)
        assert shape["additionalProperties"] is False
        for key, item in value.items():
            validate(item, shape["properties"][key])
    elif kind == "array":
        assert isinstance(value, list)
        for item in value:
            validate(item, shape["items"])
    elif kind == "integer":
        assert type(value) is int and value >= shape["minimum"]
    elif kind == "string":
        assert isinstance(value, str)
    else:
        assert kind is None


class Runner:
    def __init__(self, work):
        self.work = work
        for name in ["demo", "crates", ".cargo", "vendor"]:
            shutil.copytree(ROOT / name, work / name, ignore=shutil.ignore_patterns("target", ".git"))
        for name in ["Cargo.toml", "Cargo.lock"]:
            shutil.copyfile(ROOT / name, work / name)
        self.demo = work / "demo"
        self.env = dict(os.environ, CARGO_HOME=str(work / "home"),
                        CARGO_TARGET_DIR=str(work / "target"), CARGO_NET_OFFLINE="true",
                        PATH=str(work / "target/debug") + os.pathsep + os.environ["PATH"])
        tool = Path(os.environ.get("CORE_BIN",ROOT / "bin/cargo-core")).resolve()
        if not tool.is_file():
            raise RuntimeError("provide a prebuilt checker in CORE_BIN")
        self.env["PATH"]=str(tool.parent)+os.pathsep+os.environ["PATH"]
        assert Path(shutil.which("cargo-core",path=self.env["PATH"])).resolve()==tool
        self.binary=tool
        self.digest=hashlib.sha256(tool.read_bytes()).hexdigest()

    def command(self, args, expected=0, cwd=None):
        p = subprocess.run(["cargo", *args], cwd=cwd or self.demo, env=self.env,
                           capture_output=True, text=True, timeout=180)
        if expected is not None and p.returncode != expected:
            raise AssertionError((args, p.returncode, p.stdout[-1000:], p.stderr[-1000:]))
        return p

    def core(self, expected, args=(), cwd=None):
        p = self.command(["core", "check", *RULES, "--json", *args], expected, cwd)
        assert hashlib.sha256(self.binary.read_bytes()).hexdigest()==self.digest
        obj = json.loads(p.stdout)
        validate(obj, SCHEMA)
        assert obj["status"] == ("PASS", "REJECT", "UNKNOWN", "ERROR")[expected]
        assert obj["coverage"]["unknown"] == sum(d["severity"] == "unknown" for d in obj["diagnostics"])
        assert str(self.work) not in p.stdout
        for d in obj["diagnostics"]:
            for span in [d["span"], *d["secondary"]]:
                assert not Path(span["file"]).is_absolute()
                assert span["start"] <= span["end"]
        return obj

    def write(self, name, data):
        (self.demo / name).write_text(data)

    def restore(self, name):
        self.write(name, (ROOT / "demo" / name).read_text())

    def four(self):
        logs = {}
        for v in ORACLE["versions"]:
            self.write(SCALE, (ROOT / v["file"]).read_text())
            obj = self.core(v["exit"])
            assert obj["status"] == v["status"]
            if v["code"] is None:
                for k in ["roots", "checked"]:
                    assert obj["coverage"][k] == v[k]
                assert not obj["diagnostics"]
            else:
                hits = [d for d in obj["diagnostics"] if d["code"] == v["code"]
                        and d["source"] == v.get("source", "core")
                        and all(d[k] == v[k] for k in ("reason", "path") if k in v)]
                assert hits, obj
                hit = hits[0]
                if "path" in v:
                    assert hit["symbol"] == ORACLE["root"]
                span = hit["span"]
                buf = (self.demo / span["file"]).read_bytes()
                section = buf[span["start"]:span["end"]].decode()
                assert section == {"ALLOC": "::std::boxed::Box::new(n)", "UNKNOWN": "fetch(n)",
                                   "E0308": "true"}[hit["code"]], section
            native = {}
            for cmd in ["check", "test"]:
                run = self.command([cmd, "--frozen"], v["native"])
                if v["native"]:
                    assert "E0308" in run.stderr
                elif cmd == "test":
                    assert "preserves_all_boundary_values ... ok" in run.stdout
                native[cmd] = run.returncode
            logs[v["id"]] = dict(core_exit=v["exit"], response=obj, native=native)
            print(v["id"], obj["status"], native, flush=True)
        assert len({v["response"]["snapshot"] for v in logs.values()}) == 4
        self.restore(SCALE)
        assert self.core(0) == logs["V1"]["response"]
        self.command(["check", "--frozen"])
        self.command(["test", "--frozen"])
        print("V1 restored, identical response and green native tests", flush=True)
        return logs


def main():
    if not __debug__:
        raise SystemExit("Do not disable validation with -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, help="write JSON records to a new or local results directory")
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="core-071-") as tmp:
        runner = Runner(Path(tmp).resolve())
        results = {"four.json": runner.four()}
        if args.extended:
            from boundaries import exercise
            results["boundaries.json"] = exercise(runner)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, data in results.items():
            (args.out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
