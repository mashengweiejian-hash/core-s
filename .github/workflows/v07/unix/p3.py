"""Independent, Unix control for the original upstream library."""
import csv
import sys
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(sys.argv[2]).resolve()
NAME = 'pkg-config-0.3.34'
ARCHIVE = 'f6b464fbc74e149a392436b17d523f769e057cb6877f6a5c4618bc6f11800548'
COMMIT = 'a8852cc148f8f7d504bf3a62444c298dcd3637f0'
LIB = '30aa8db7d5e696f19306731710161afa595bc6b22f76a014e40fbf1dac715b81'
CASES = [
    # ID, HOST, TARGET, PKG_CONFIG_ALLOW_CROSS, expected, metadata prints.
    ('missing-both', None, None, None, 'true', 0),
    ('empty-host-missing-target', b'', None, None, 'true', 0),
    ('missing-target', b'host', None, None, 'false', 3),
    ('missing-host', None, b'target', None, 'false', 3),
    ('equal', b'host', b'host', None, 'true', 0),
    ('valid-different', b'host', b'target', None, 'false', 12),
    ('valid-different-allow', b'host', b'target', b'1', 'true', 4),
    ('valid-different-refuse', b'host', b'target', b'0', 'false', 4),
    ('invalid-target', b'host', b'\xff', None, 'panic', 0),
    ('invalid-host', b'\xff', b'target', None, 'panic', 0),
    ('invalid-unequal', b'\xfe', b'\xff', None, 'panic', 0),
    ('invalid-equal-early', b'\xff', b'\xff', None, 'true', 0),
    ('invalid-host-no-target', b'\xff', None, None, 'false', 3),
    ('invalid-target-no-host', None, b'\xff', None, 'false', 3),
    ('invalid-with-override', b'host', b'\xff', b'1', 'panic', 0),
]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def exercise(exe, arm, case):
    name, host, target, allow, expected, prints = case
    env = {b'RUST_BACKTRACE': b'1'}
    for key, value in [(b'HOST', host), (b'TARGET', target), (b'PKG_CONFIG_ALLOW_CROSS', allow)]:
        if value is not None:
            env[key] = value
    p = subprocess.run([exe, arm], env=env, capture_output=True, cwd=exe.parent, timeout=10)
    lines = p.stdout.decode('ascii').splitlines()
    count = sum(s.startswith('cargo:rerun-if-env-changed=') for s in lines)
    assert count == prints, (name, arm, count, prints)
    site, frames = '', []
    try:
        if expected == 'panic':
            assert p.returncode == 101 and len(lines) == count
            error = p.stderr.decode(errors='replace')
            loc = re.search(r'pkg-config-0\.3\.34/src/lib\.rs:(\d+):\d+:\nHOST or TARGET environment variable is not valid unicode: ', error)
            assert loc and loc.group(1) == '674', (name, 'panic identity')
            site = 'src/lib.rs:' + loc.group(1)
            for ln in error.splitlines():
                if re.search(r'^\s*\d+: ', ln) and 'pkg_config' in ln and '::target' in ln:
                    symbol = ln.split(': ', 1)[1].strip()
                    assert re.fullmatch(r'[A-Za-z_0-9:<>.\[\]]+', symbol)
                    frames.append(symbol)
            assert len(frames) == (3 if arm == 'entry' else 2), (arm, frames)
            assert 'targeted_env_var' in frames[0] and 'Config' in frames[0]
            assert 'Config' in frames[1] and 'target_supported' in frames[1]
            if arm == 'entry':
                assert 'Config' not in frames[2] and 'target_supported' in frames[2]
            observed = 'panic'
        else:
            assert p.returncode == 0 and not p.stderr and len(lines) == count + 1
            assert lines[-1] == 'return ' + expected
            observed = lines[-1].split()[1]
    except AssertionError:
        print(name, arm, p.stderr.decode(errors='replace').replace(str(exe.parents[2]), '<TEMP>'),
              file=sys.stderr, flush=True)
        raise
    def field(value):
        return 'absent' if value is None else '0x' + value.hex()
    return dict(case=name, arm=arm, HOST=field(host), TARGET=field(target),
                PKG_CONFIG_ALLOW_CROSS=field(allow), expected=expected, observed=observed,
                exit=p.returncode, metadata=count, location=site, stack=' -> '.join(reversed(frames)))


CONTROLS = {'Cargo.toml': b'[package]\nname = "native-control"\nedition = "2021"\nversion = "0.0.0"\npublish = false\n\n[workspace]\n\n[dependencies]\npkg-config = { path = "../pkg-config-0.3.34" }\n\n[build-dependencies]\npkg-config = { path = "../pkg-config-0.3.34" }\n\n[[bin]]\nname = "native-control"\npath = "witness.rs"\n', 'witness.rs': b'#![allow(deprecated)]\nuse std::env;\n\nfn main() {\n    let value = match env::args().nth(1).as_deref() {\n        Some("entry") => pkg_config::target_supported(),\n        Some("instance") => pkg_config::Config::new().target_supported(),\n        _ => unreachable!(),\n    };\n    println!("return {value}");\n}\n', 'build.rs': b'#![allow(deprecated)]\nuse std::{env, fs, path::PathBuf};\n\nfn main() {\n    let host = env::var("HOST").unwrap();\n    let target = env::var("TARGET").unwrap();\n    assert!(!host.is_empty() && host == target);\n    assert!(pkg_config::target_supported());\n    assert!(pkg_config::Config::new().target_supported());\n    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());\n    fs::write(out.join("cargo-native.txt"), host).unwrap();\n}\n'}


def main():
    assert __debug__ and sys.platform in ("darwin", "linux")
    HERE.mkdir()
    archive = Path(sys.argv[1]).resolve(strict=True)
    assert digest(archive)==ARCHIVE
    for name,source in CONTROLS.items():
        (HERE/name).write_bytes(source)
    rustc = subprocess.check_output(['rustc', '-vV'], text=True).splitlines()
    host = next(s[6:] for s in rustc if s.startswith('host: '))
    with tempfile.TemporaryDirectory(prefix='p3-') as temp:
        root = Path(temp).resolve()
        with tarfile.open(archive) as arc:
            assert all(e.name.startswith(NAME+'/') and (e.isfile() or e.isdir()) for e in arc)
            arc.extractall(root, filter='data')
        upstream = root/NAME
        assert json.loads((upstream/'.cargo_vcs_info.json').read_text())['git']['sha1'] == COMMIT
        assert digest(upstream/'src/lib.rs') == LIB
        inputs = {p: digest(p) for p in upstream.rglob('*') if p.is_file()}
        app = root/'app'
        app.mkdir()
        for name in ('Cargo.toml', 'witness.rs', 'build.rs'):
            shutil.copyfile(HERE/name, app/name)
        env = {k: os.environ[k] for k in ('HOME','PATH','TMPDIR','RUSTUP_HOME','RUSTUP_TOOLCHAIN') if k in os.environ}
        env.update(CARGO_HOME=str(root/'cargo'), CARGO_TARGET_DIR=str(root/'target'), CARGO_NET_OFFLINE='true')
        subprocess.run(['cargo','generate-lockfile','--offline'], cwd=app, env=env, check=True)
        messages = subprocess.check_output(['cargo','build','--frozen','--message-format=json'],
                                           cwd=app, env=env)
        events = [json.loads(line) for line in messages.splitlines()]
        debug = root/'target/debug'
        binary, = [e for e in events if e['reason'] == 'compiler-artifact'
                   and e['target']['name'] == 'native-control' and e['target']['kind'] == ['bin']]
        assert Path(binary['executable']).samefile(debug/'native-control')
        build, = [e for e in events if e['reason'] == 'build-script-executed'
                  and e['package_id'] == binary['package_id']]
        marker = (Path(build['out_dir'])/'cargo-native.txt').resolve(strict=True)
        assert marker.is_relative_to(debug/'build') and marker.read_bytes() == host.encode()
        print('cargo-native', marker.relative_to(root), host, flush=True)
        print('target/debug/.cargo-lock', (debug/'.cargo-lock').is_file(), flush=True)
        rows = [exercise(debug/'native-control', arm, case) for arm in ('entry','instance') for case in CASES]
        assert inputs == {p: digest(p) for p in upstream.rglob('*') if p.is_file()}
        receipt = dict(utc=datetime.now(timezone.utc).isoformat(), compiler=rustc[0],
                       cargo=subprocess.check_output(['cargo','-V'], text=True).strip(),
                       upstream=NAME, archive=ARCHIVE, revision=COMMIT, source=LIB,
                       pristine_files=len(inputs), lock=digest(app/'Cargo.lock'),
                       cargo_native=dict(HOST=host,TARGET=host,entry=True,instance=True),
                       children=len(rows), panic_count=sum(r['exit']==101 for r in rows),
                       returned=sum(r['exit']==0 for r in rows), controls_sha256={f:digest(HERE/f)
                           for f in ('Cargo.toml','witness.rs','build.rs')})
    assert len(rows)==30 and receipt['panic_count']==8 and receipt['returned']==22
    with (HERE/'results.csv').open('w') as out:
        csvout = csv.DictWriter(out, fieldnames=rows[0], lineterminator='\n')
        csvout.writeheader()
        csvout.writerows(rows)
    receipt['results_sha256'] = digest(HERE/'results.csv')
    (HERE/'receipt.json').write_text(json.dumps(receipt, indent=2)+'\n')
    print(receipt['children'], 'controls checked;', receipt['panic_count'], 'panic observations')


if __name__ == '__main__':
    main()
