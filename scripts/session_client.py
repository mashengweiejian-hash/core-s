"""Reference stdio client for core.session.v1. One caller owns the UI event loop.

Call invalidate on observed edits (before painting any more frames), and close
on loss of trust. Only Workspace.visible holds current check evidence. The
transport helpers are intentionally separate so tests can delay real replies.
"""
from copy import deepcopy
import json
from pathlib import Path
from queue import Queue
import re
import shutil
import subprocess
from threading import Thread

PROTOCOL = "core.session.v1"
LIMIT = 1 << 20


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def frame(body):
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def request(key, method, params):
    return frame(encode(dict(jsonrpc="2.0", id=key, method=method, params=params)))


def read_frame(stream):
    header = stream.readline(64)
    if not header:
        return None
    match = re.fullmatch(rb"Content-Length: ([1-9][0-9]{0,8})\r\n", header)
    if not match or stream.readline(3) != b"\r\n":
        raise ValueError("non-protocol output")
    size = int(match[1])
    if size > 16 * LIMIT:
        raise ValueError("oversized response")
    body = stream.read(size)
    if len(body) != size:
        raise ValueError("truncated response")
    message = json.loads(body.decode("utf-8"))
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError("invalid response")
    return message


def receive(stream, inbox):
    # The pipe reader never mutates view state. Only the event loop publishes.
    try:
        while (message := read_frame(stream)) is not None:
            inbox.put(message)
    except (OSError, ValueError) as exc:
        inbox.put(exc)
    finally:
        inbox.put(None)


class Workspace:
    def __init__(self, scope, alive):
        self.scope = scope
        self.alive = alive
        self.active = {}
        self._visible = None
        self.saved = True

    @property
    def visible(self):
        if not self.alive():
            self.withdraw()
        return self._visible

    def withdraw(self, key=None):
        self._visible = None
        if key is None:
            self.active.clear()
        else:
            self.active.pop(key, None)

    def render(self, key, result):
        """Check the exact live subscription a second time at display time."""
        job = self.active.pop(key, None)
        if job is None or not self.saved or not self.alive():
            raise RpcError(-32001, "STALE")
        method, issued, expected = job
        report = result["report"]
        snap = result["snapshot"]
        codes = {"PASS": 0, "REJECT": 1, "UNKNOWN": 2, "CONDITIONAL": 2}
        if method != "check":
            codes = {"PASS": 0, "NOT_FOUND": 2, "AMBIGUOUS": 2}
        current = self.visible
        if (issued != encode(self.scope) or issued != encode(result["scope"])
                or not key.startswith(self.scope["epoch"] + ":")
                or not re.fullmatch(r"s_[0-9a-f]{64}", snap) or report["snapshot"] != snap
                or report["command"] != method or report["schema"] != self.scope.get("evidence", "core.agent.v1")
                or report.get("rules") != (self.scope["rules"] if self.scope["rules"] in ("v0.6","v0.8","v1.0") else None)
                or self.scope.get("target") != report.get("platform", {}).get("triple")
                or report["status"] not in codes or type(result["exit_code"]) is not int
                or result["exit_code"] != codes[report["status"]]
                or (expected is not None and
                    (snap != expected or not current or current["snapshot"] != snap))):
            self.withdraw()
            raise RpcError(-32001, "STALE")
        if method == "check":
            self._visible = deepcopy(report)
        return report


class Client:
    """Trusted local, synchronous pilot. The embedding owns filesystem events."""
    def __init__(self, cwd, env):
        cli = shutil.which("cargo-core", path=env["PATH"])
        if not cli:
            raise RuntimeError("cargo-core missing from trusted PATH")
        self.p = subprocess.Popen([cli, "core", "serve", "--stdio"], cwd=cwd, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.inbox = Queue()
        self.reader = Thread(target=receive, args=(self.p.stdout, self.inbox), daemon=True)
        self.reader.start()
        self.epoch = None
        self.serial = 0
        self.events, self.replies, self.outstanding = [], {}, set()
        self.workspaces = {}
        self.counters = None
        self.last_exit_code = None

    def __enter__(self):
        try:
            r = self.call("initialize", {"protocol": PROTOCOL})
            if r["protocol"] != PROTOCOL or not r["epoch"]:
                raise ValueError("protocol mismatch")
            self.epoch, self.limits = r["epoch"], r["limits"]
            return self
        except BaseException:
            self.stop()
            raise

    def __exit__(self, kind, value, tb):
        try:
            if kind is None:
                self.retire()
                self.counters = self.call("shutdown", {})["counters"]
                if self.outstanding or self.p.wait(timeout=30) != 0:
                    raise RuntimeError("incomplete shutdown")
                if self.inbox.get(timeout=5) is not None or self.p.stderr.read():
                    raise RuntimeError("unexpected output at shutdown")
        finally:
            self.stop()

    def retire(self):
        for ws in self.workspaces.values():
            ws.withdraw()
        self.workspaces.clear()

    def stop(self):
        self.retire()
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            raise
        finally:
            self.reader.join(timeout=5)
            self.p.stdout.close()
            self.p.stderr.close()

    def send(self, method, params):
        key = 0
        if self.epoch is not None:
            self.serial += 1
            key = f"{self.epoch}:{self.serial}"
        self.outstanding.add(key)
        try:
            self.p.stdin.write(request(key, method, params))
            self.p.stdin.flush()
        except OSError:
            self.retire()
            raise
        return key

    def pump(self):
        try:
            msg = self.inbox.get(timeout=120)
            if msg is None:
                raise EOFError("service disconnected")
            if isinstance(msg, Exception):
                raise msg
            if msg.get("method") == "state":
                if msg["params"]["request"] not in self.outstanding:
                    raise ValueError("progress after terminal frame")
                self.events.append(msg["params"])
            else:
                key = msg["id"]
                if key not in self.outstanding or ("result" in msg) == ("error" in msg):
                    raise ValueError("unexpected terminal frame")
                self.outstanding.remove(key)
                self.replies[key] = msg
        except BaseException:
            self.retire()
            raise

    def wait(self, key):
        while key not in self.replies:
            self.pump()
        msg = self.replies.pop(key)
        if "error" in msg:
            err = msg["error"]
            raise RpcError(err["code"], err["message"])
        return msg["result"]

    def call(self, method, params):
        return self.wait(self.send(method, params))

    def open(self, work, rules=None, target=None, receipts=False, library=None):
        root = str(Path(work).resolve(strict=True))
        params = dict(root=root, trusted=True)
        if library is not None:
            params["library"] = library
        if rules is not None:
            params["rules"] = rules
        if target is not None:
            params["target"] = target
        if receipts:
            params.update(evidence="core.agent.v3", display_target=target or "host")
        result = self.call("open", params)
        key = result["scope"]["workspace"]
        expected = dict(params, epoch=self.epoch, workspace=key, policy="local", build="workspace",
                        rules=rules or "v0.8", generation=0, documents={})
        if (result["status"] != "STALE" or encode(result["scope"]) != encode(expected)
                or key in self.workspaces):
            raise ValueError("workspace identity mismatch")
        self.workspaces[key] = Workspace(expected, lambda: self.reader.is_alive() and self.p.poll() is None)
        return self.workspaces[key]

    def invalidate(self, ws, documents=None, saved=True, target=None):
        ws.withdraw()
        ws.saved = False
        generation = ws.scope["generation"] + 1
        if documents is None:
            documents = {"src/lib.rs": generation}
        expected = dict(ws.scope, generation=generation, documents=deepcopy(documents))
        params = dict(scope=ws.scope, documents=documents, saved=saved)
        if target is not None:
            expected["target"] = params["target"] = target
            if "display_target" in expected:
                expected["display_target"] = target
        result = self.call("invalidate", params)
        if result["status"] != "STALE" or encode(result["scope"]) != encode(expected):
            raise ValueError("generation mismatch")
        ws.scope, ws.saved = expected, saved

    def begin(self, ws):
        if self.workspaces.get(ws.scope["workspace"]) is not ws or not ws.saved:
            raise RpcError(-32001, "STALE")
        ws._visible = None
        key = self.send("check", dict(scope=ws.scope))
        ws.active[key] = ("check", encode(ws.scope), None)
        return key

    def finish(self, ws, key):
        try:
            result = self.wait(key)
        except RpcError as exc:
            active = ws.active.pop(key, None)
            if active is not None and exc.code == -32001:
                ws.withdraw()
            raise
        report = ws.render(key, result)
        self.last_exit_code = result["exit_code"]
        return report

    def check(self, ws):
        return self.finish(ws, self.begin(ws))

    def lookup(self, ws, method, symbol):
        if (method not in ("query", "impact") or self.workspaces.get(ws.scope["workspace"]) is not ws
                or not ws.visible or ws.visible["status"] != "PASS"):
            raise RpcError(-32001, "STALE")
        snapshot = ws.visible["snapshot"]
        key = self.send(method, dict(scope=ws.scope, snapshot=snapshot, symbol=symbol))
        ws.active[key] = (method, encode(ws.scope), snapshot)
        return self.finish(ws, key)

    def cancel(self, ws, key=None):
        ws.withdraw(key)
        params = dict(scope=ws.scope)
        if key is not None:
            params["request"] = key
        return self.call("cancel", params)

    def close(self, ws):
        ws.withdraw()
        self.workspaces.pop(ws.scope["workspace"], None)
        return self.call("close", dict(scope=ws.scope))
