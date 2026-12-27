"""Public CI diagnostics only. Never process a local or private run."""
from pathlib import Path
import hashlib
import os
import re
import secrets
import subprocess
import sys


def public():
    if (sys.platform not in ("linux", "win32") or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("GITHUB_REPOSITORY") != "mashengweiejian-hash/core-s"
            or os.getenv("CORE_RUNNER_ENVIRONMENT") != "github-hosted"):
        raise RuntimeError("requires an isolated public GitHub runner")


def redact(text):
    for key in ("GITHUB_WORKSPACE", "CARGO_HOME", "RUSTUP_HOME", "RUNNER_TEMP",
                "RUNNER_TOOL_CACHE", "USERPROFILE", "HOME", "TMPDIR", "TEMP"):
        value = os.getenv(key)
        if value and len(value) > 3:
            pattern = r"[/\\]".join(map(re.escape, re.split(r"[/\\]", value.rstrip("\\/"))))
            text = re.sub(pattern, "<"+key+">", text, flags=re.I)
    for key, value in os.environ.items():
        if len(value) >= 8 and re.search(r"TOKEN|SECRET|PASSWORD|_KEY$|CREDENTIAL|SIGNATURE", key, re.I):
            text = text.replace(value, "<redacted>")
    text = re.sub(r"(?i)\b(https?://)[^/\s]+@", r"\1<redacted>@", text)
    text = re.sub(r'''(?i)(https?://[^\s?'"]+)\?[^\s'"]+''', r"\1?<redacted>", text)
    text = re.sub(r"(?i)(authorization\s*[:=]\s*|(?:access_token|token|password|secret)\s*[:=]\s*|bearer\s+)[^\r\n]+",
                  r"\1<redacted>", text)
    text = re.sub(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+", "<redacted>", text)
    text = re.sub(r"(?i)(?:[a-z]:[/\\]Users|/Users|/home)[/\\][^/\\\s]+", "<HOME>", text)
    return text


def publish(name, data):
    public()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.startswith("local-"):
        raise ValueError("invalid public stage")
    dest = Path(os.environ["GITHUB_WORKSPACE"])/"diagnostics"
    dest.mkdir(exist_ok=True)
    if dest.is_symlink() or dest.resolve().parent != Path(os.environ["GITHUB_WORKSPACE"]).resolve():
        raise ValueError("invalid output folder")
    body = redact(data.decode("utf-8", errors="replace"))
    file = dest/(name+".log")
    with file.open("xb") as out:
        out.write(body.encode("utf-8"))
    marker = secrets.token_hex(24)
    print("diagnostic", file.name, hashlib.sha256(file.read_bytes()).hexdigest(), flush=True)
    print(f"::stop-commands::{marker}", flush=True)
    print(body, flush=True)
    print(f"::{marker}::", flush=True)


def execute(name, argv):
    public()
    p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    publish(name, p.stdout)
    print(name, "exit", p.returncode, flush=True)
    return p.returncode


if __name__ == "__main__":
    sys.exit(execute(sys.argv[1], sys.argv[2:]))
