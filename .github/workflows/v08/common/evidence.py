"""Hosted observers only. Export exact receipts from the fixed public suite on success or HOLD."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys

from diagnostics import public, redact


STAGES = ("rules p2 fmt clippy workspace matrix cost wire git enqueue session parity reuse lsp "
          "guard pr readonly public p3 bare layout guards os-editor observation native editor history").split()
RECEIPTS = {
    "": "events.jsonl quiet.jsonl result.json HOLD.json STOP rules.json lock.json summary.json",
    "cost": "plan.json result.json HOLD.json",
    # This JSONL holds numeric timings, fingerprints and counters. No stdout or stderr.
    "cost/service": ("plan.json raw.jsonl summary.json reuse-starter.json reuse-concrete.json "
                     "published-starter.json published-concrete.json"),
    "cost/cli": ("schedule.json samples.jsonl result.json starter-edit.json starter-warm.json "
                 "concrete-edit.json concrete-warm.json"),
    "native": ("start.json events.jsonl receipt_binding.jsonl replay_receipt.jsonl broker.jsonl "
               "views.jsonl v0.3.jsonl v0.4.jsonl invoice-v0.4.jsonl invoice-v0.5.jsonl "
               "invoice-v0.6.jsonl install.json bundle.sha256 negative.json complete.json failure.json"),
    "editor": ("driver.json receipt.json first-monitor-error.json exit-restricted.json exit-edit.json "
               "exit-incompatible.json exit-disabled.json exit-removed.json"),
    "g5": ("pr.json readonly.json rc-guard.json public-experience.json public-result.json "
           "public-projection.json"),
}
RECEIPTS["os"]="bare.json layout.json guards.json cost-v08.json"
RECEIPTS["os-editor"]=RECEIPTS["editor"]+" exit-mismatch.json records.json failed-editor.json"
if sys.platform == "win32":
    STAGES.append("channel")
    RECEIPTS[""] += " channel.json"
if sys.platform == "linux":
    RECEIPTS.update(history="history.json ledger.jsonl replays.jsonl bindings.json",
                    p3="receipt.json results.csv")

# Logs are never collected from observations/. Only diagnostics.publish can populate
# this separate folder, on a public hosted runner. Never derive a name from log data.
DIAGNOSTICS = {
    *STAGES, "preflight", "prepare", "build", "barrier", "seal", "seals", "suite", "native-trace", "cost-detail",
    *("native-" + n for n in (
        "sdk native onboard timing-v0.5 timing-v0.6 starter diff historical-diff receipt_binding "
        "replay_receipt broker views reference-style m2a m2b top_up m2c slices m3 public-v0.3 "
        "public-v0.4 invoice-v0.4 invoice-v0.5 invoice-v0.6 demos v0.6-starter v0.6-credit "
        "v0.6-file-link v0.6-queue-demo packages client install v0.6-ordinary v0.6-binstall "
        "rollback").split()),
}
SENSITIVE = re.compile(
    r"(?i)\b(?:file://|gh[pousr]_|github_pat_|bearer\s+)|-----BEGIN [A-Z ]*PRIVATE KEY|"
    r"(?:^|[\s'\"=(])(?:[a-z]:[/\\]|[/\\]{2})|"
    r"[/\\](?:users|volumes|private|home|tmp|var|runner|opt|root|__w|_temp|_work|program files)[/\\]|"
    r"\b(?:fn\s+[a-z_]\w*\s*\(|use\s+(?:std|crate)::)|#!?\[|(?:include_str|include_bytes)!\(")
INSTALL = re.compile(
    r"(?:https://github\.com/mashengweiejian-hash/core-s)?/releases/download/v0\.7\.0/"
    r"cargo-core-v0\.7\.0-x86_64-(?:unknown-linux-gnu\.tar\.gz|pc-windows-msvc\.zip)")


def require(value):
    if not value:
        raise ValueError("unsafe or malformed public evidence")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def names():
    for folder, files in RECEIPTS.items():
        for filename in files.split():
            yield (Path(folder) / filename).as_posix()
    for name in STAGES:
        yield f"exits/{name}.json"
        yield f"watch/{name}/result.json"
    for iteration in ("first", "second"):
        for version in ("", "v0.6/"):
            for ext in ("json", "md"):
                yield f"matrix/{iteration}/{version}capabilities.{ext}"
    for label in sorted(DIAGNOSTICS):
        yield f"diagnostics/{label}.log"
    # Nested history and editor log names use the first 16 hex digits of a
    # public relative-path digest. No unconstrained log or directory recursion.
    directory = Path.cwd().resolve() / "diagnostics"
    if (directory.is_dir() and not directory.is_symlink() and not directory.is_junction()
            and directory.resolve(strict=True) == directory):
        for entry in directory.iterdir():
            if re.fullmatch(r"(?:history|editor)-[0-9a-f]{16}\.log", entry.name):
                yield f"diagnostics/{entry.name}"


def read(root, rel):
    path = root
    parts = Path(rel).parts
    for i, name in enumerate(parts):
        path /= name
        try:
            st = path.lstat()
        except FileNotFoundError:
            return None
        require(not path.is_symlink() and not path.is_junction() and path.resolve(strict=True) == path)
        if i + 1 < len(parts):
            require(stat.S_ISDIR(st.st_mode))
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    with path.open("rb") as stream:
        require(os.path.samestat(os.fstat(stream.fileno()), st))
        data = stream.read()
        require(len(data) == st.st_size and os.path.samestat(path.lstat(), st))
    return data


def no_duplicates(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs))
    return value


def inspect(rel, value):
    if isinstance(value, dict):
        for key, item in value.items():
            require(key.lower() not in ("stdout", "stderr", "commandline", "environ", "authorization"))
            inspect(rel, key)
            inspect(rel, item)
    elif isinstance(value, list):
        for item in value:
            inspect(rel, item)
    elif isinstance(value, str):
        # These are the artificial tar/zip rejection vectors and public install URL.
        if rel == "native/negative.json" and re.fullmatch(r"(?:zip|tar):(?:C:/file|/abs)", value):
            return
        if rel == "native/install.json" and (value == "/" or INSTALL.fullmatch(value)):
            return
        require(not SENSITIVE.search(value) and not value.startswith(("/", "\\"))
                and not re.search(r"(?i)https?://", value) and "\x00" not in value)


def payload(rel, data, sources):
    if rel.startswith("matrix/"):
        version = "v0.6" if "/v0.6/" in rel else "v0.5"
        require(sha(data) == sources[f"docs/{version}/{Path(rel).name}"])
        return data
    text = data.decode("utf-8")
    if rel.startswith("diagnostics/"):
        # Reapply the same sanitizer and screen for surviving absolute paths,
        # source/context lines and secrets. Do not package any raw child log.
        redacted = redact(text)
        return "".join("<redacted>\n" if SENSITIVE.search(line) or line.startswith("    ") else line
                       for line in redacted.splitlines(keepends=True)).encode()
    require(redact(text) == text)
    if rel == "STOP":
        require(re.fullmatch(r"HOLD [A-Za-z0-9-]{1,80} [A-Za-z0-9-]{1,80}\r?\n", text))
    elif rel == "native/bundle.sha256":
        require(len(text.splitlines()) == 2 and all(
            re.fullmatch(r"[0-9a-f]{64}  cargo-core[A-Za-z0-9._-]*", line) for line in text.splitlines()))
    elif rel == "p3/results.csv":
        rows = list(csv.reader(io.StringIO(text), strict=True))
        require(rows and rows[0] == ("case arm HOST TARGET PKG_CONFIG_ALLOW_CROSS expected observed "
                                    "exit metadata location stack").split())
        require(all(len(row) == len(rows[0]) for row in rows))
        inspect(rel, rows)
    else:
        require(rel.endswith((".json", ".jsonl")))
        for line in (text.splitlines() if rel.endswith(".jsonl") else [text]):
            obj = json.loads(line, object_pairs_hook=no_duplicates)
            require(isinstance(obj, (dict, list)))
            inspect(rel, obj)
    return data


def main():
    public()
    root = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
    require(__debug__ and sys.version_info >= (3, 12) and root == Path.cwd().resolve()
            and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
            and os.environ["GITHUB_REF"] == "refs/heads/dev/v0.8-rc2")
    dest = root / "proof"
    dest.mkdir(mode=0o700)
    sources = json.loads(Path(__file__).with_name("inputs.json").read_bytes())["sources"]
    refused, sums = {}, {}

    def put(name, data):
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
        require(sha(target.read_bytes()) == sha(data))
        sums[name] = sha(data)

    for rel in sorted(names()):
        try:
            file = rel if rel.startswith("diagnostics/") else "observations/" + rel
            data = read(root, file)
            if data is not None:
                put(rel, payload(rel, data, sources))
        except Exception as exc:
            # A truncated or ineligible receipt cannot invalidate the other evidence.
            # Keep the first failure, withhold the affected body and fail the export.
            refused[rel] = type(exc).__name__
    if refused:
        put("export-HOLD.json", json.dumps(refused, sort_keys=True, indent=2).encode() + b"\n")
    manifest = "".join(f"{digest}  {name}\n" for name, digest in sorted(sums.items())).encode()
    with (dest / "SHA256SUMS").open("xb") as stream:
        stream.write(manifest)
    print("public receipts", len(sums), sha(manifest), "withheld", len(refused), flush=True)
    return int(bool(refused))


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as error:
        print("HOLD public evidence", type(error).__name__, flush=True)
        code = 1
    sys.exit(code)
