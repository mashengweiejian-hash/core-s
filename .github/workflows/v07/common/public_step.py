"""Public hosted jobs only. Preserve the child's return code and full failure output."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback

from diagnostics import public, publish


def nested(root):
    """Include the failed step's redirected output, never the whole workspace."""
    public()
    if root.resolve() != Path(os.environ["GITHUB_WORKSPACE"]).resolve()/"observations":
        raise ValueError("unexpected evidence root")
    hold = root/"HOLD.json"
    if not hold.is_file() or hold.is_symlink():
        return
    phase = json.loads(hold.read_bytes())["phase"]
    if not re.fullmatch(r"[a-z0-9-]+", phase) or phase.startswith("local-"):
        return

    def emit(label, path):
        if path.is_file() and path.resolve() == root.resolve()/path.relative_to(root):
            publish(label, path.read_bytes())

    emit(phase, root/"logs"/(phase+".log"))
    if phase == "native":
        emit("native-trace", root/"native/failure.txt")
        events = root/"native/events.jsonl"
        if events.is_file() and not events.is_symlink():
            rows = events.read_bytes().splitlines()
            if rows:
                label = json.loads(rows[-1])["stage"]
                if re.fullmatch(r"[A-Za-z0-9_.-]+", label):
                    emit("native-"+label, root/"native"/(label+".log"))
    elif phase in ("editor","history"):
        for sub in ((phase,phase+"-raw") if phase=="history" else (phase,)):
            for file in (root/sub).rglob("*.log"):
                if file.is_file() and file.stat().st_size:
                    import hashlib
                    emit(phase+"-"+hashlib.sha256(str(file.relative_to(root)).encode()).hexdigest()[:16],file)
    elif phase == "legacy":
        for v in ("v0.1","v0.2","v0.3","v0.4","v0.5"):
            folder = root/"legacy"/("g2-"+v)
            if not (folder/"complete.json").exists():
                emit("legacy-"+v, folder/(v+".log"))
    elif phase == "public":
        for path in (root/"public").glob("*/*/*.err"):
            if path.stat().st_size:
                emit("public-"+"-".join(path.parts[-3:]), path)
    elif phase == "cost":
        emit("cost-detail",root/"cost/HOLD.json")
        for path in (root/"cost/raw").glob("*.stderr"):
            if path.stat().st_size:
                emit("cost-"+path.name, path)


def main(label, cmd):
    public()
    try:
        if label == "suite":
            # Publish progress only for stage markers. Preserve all child bytes on failure.
            buf = bytearray()
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
                for line in child.stdout:
                    buf.extend(line)
                    if re.fullmatch(rb"(linux|win32) [a-zA-Z0-9_-]+ (start|exit|PASS|HOLD) [0-9.]+", line.strip()):
                        print(line.strip().decode("ascii"), flush=True)
                result = subprocess.CompletedProcess(cmd, child.wait(), bytes(buf))
        else:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except Exception:
        publish(label, traceback.format_exc().encode())
        return 1
    if result.returncode:
        publish(label, result.stdout or f"{label} returned {result.returncode}\n".encode())
        if label == "suite":
            nested(Path(os.environ["GITHUB_WORKSPACE"])/"observations")
    elif label != "suite":
        from diagnostics import redact
        print(redact(result.stdout.decode("utf-8", errors="replace")), flush=True)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
