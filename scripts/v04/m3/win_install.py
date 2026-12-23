"""Live Win32 denial tests against the installed program, not its archive."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import time

from win_probe import (LIST_DIRECTORY, READ_DATA, SHARING_VIOLATION, DELETE, WRITE_DATA,
                       independent, native, released, request)


@contextlib.contextmanager
def running(binary, work):
    # Keep the real installed CLI alive in its first metadata call. Only the
    # fixture is compiled. No executable under test is rebuilt or suspended.
    ready = work / "ready"
    go = work / "release"
    stub = work / "gate.rs"
    stub.write_text('''
fn main() {
    assert_eq!(std::env::args().nth(1).unwrap(), "metadata");
    std::fs::write("ready", b"metadata").unwrap();
    for _ in 0..1500 {
        if std::path::Path::new("release").exists() { std::process::exit(1) }
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    std::process::exit(4)
}
''')
    gate = work / "gate.exe"
    subprocess.run(["rustc", "--edition=2021", stub, "-o", gate], cwd=work, check=True)
    with subprocess.Popen([binary, "check", "--json"], cwd=work,
                          env=dict(os.environ, CARGO=str(gate), CARGO_NET_OFFLINE="true"),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            start = time.monotonic()
            while not ready.exists():
                assert p.poll() is None and time.monotonic()-start < 10
                time.sleep(.01)
            assert p.poll() is None
            yield
            assert p.poll() is None
        finally:
            go.touch()
            p.communicate(timeout=5)
    assert p.returncode != 0


def checks(work, path, binary, restore, upgrade, remove):
    log = work / "sharing.jsonl"

    def event(obj, step, code):
        row = json.dumps(dict(object=obj, step=step, winerror=code))
        print(row, flush=True)
        with log.open('a', encoding='utf8') as out:
            print(row, file=out)

    independent(event)

    def contents():
        return {p.name:p.read_bytes() for p in path.iterdir()}

    original = contents()
    mapped = work/"running"
    mapped.mkdir()
    for name, obj, holder in (("directory", path, native(path, LIST_DIRECTORY, 3)),
                              ("executable", binary, native(binary, READ_DATA, 3)),
                              ("image", binary, running(binary, mapped))):
        assert contents() == original
        with holder:
            def reject(scenario, access=DELETE):
                for step, action in (("upgrade", upgrade), ("uninstall", remove)):
                    code = request(obj, access)
                    event(scenario, "before-" + step, code)
                    assert code == SHARING_VIOLATION, (scenario, step, code)
                    try:
                        action()
                    except OSError as exc:
                        event(scenario, "deny-" + step, exc.winerror)
                        assert exc.winerror == SHARING_VIOLATION
                    else:
                        raise AssertionError((scenario, step, "accepted conflicting change"))
                    assert contents() == original
                    assert request(obj, access) == SHARING_VIOLATION
                    event(scenario, step + "-unchanged", 0)
            if name == "image":
                for tag, right in (("delete", DELETE), ("write", WRITE_DATA), ("combined", DELETE | WRITE_DATA)):
                    event(name, "mapped-only-" + tag, request(obj, right))
                with native(obj, READ_DATA, 3):
                    reject("image-and-handle")
                reject("image-only-delete-write", DELETE | WRITE_DATA)
            else:
                reject(name)
        released(obj, name, event)
        if name == "image":
            released(obj, "image-delete-write", event, DELETE | WRITE_DATA)
        upgrade()
        assert contents() != original
        event(name, "upgrade-recovered", 0)
        remove()
        assert not path.exists()
        event(name, "uninstall-recovered", 0)
        restore()
        assert contents() == original
