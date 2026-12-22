"""Regular G5 pairs. Both CLIs use the same audited v0.3.0 SDK."""
from collections import Counter
from pathlib import Path
from statistics import median
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from transfer import crate, sha
from freeze import BASE, TREE, export, host, read

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from check_m3 import OPEN, LEAK, SAFE, PAY

EXE = '.exe' if os.name == 'nt' else ''
BOTH = OPEN + OPEN[OPEN.index('#[core_contracts::contract(no_alloc'):].replace('fn pay', 'fn remit')
SCENES = {
    'pass': (SAFE+'pub fn run(value:u8)->u8{value}', 0),
    'one': (OPEN+LEAK, 1),
    'two': (BOTH+LEAK, 2),
    'empty': (OPEN.split('#[core_contracts::contract(no_alloc')[0]+LEAK, 0)
}


def setup(work):
    work.mkdir(mode=0o700)
    (work/'report').mkdir()
    compiler = work/('rustc'+EXE)
    subprocess.run(['rustc', '--edition=2021', HERE/'rustc_observer.rs', '-o', compiler], check=True)
    return compiler


def environment(work, home, target, prefix, compiler):
    home.mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ, CARGO_TARGET_DIR=str(target), PATH=str(prefix)+os.pathsep+os.environ['PATH'],
               HOME=str(home), USERPROFILE=str(home), RUSTC=str(compiler),
               M1_COMPILER=shutil.which('rustc'), M1_LOG=str(work/'units'))
    if 'RUSTUP_HOME' not in env:
        env['RUSTUP_HOME'] = str(Path.home()/'.rustup')
    return env


def content(target):
    return sum(x.stat().st_size for x in target.rglob('*') if not x.is_symlink() and x.is_file())


PACKAGES = ('core-contracts', 'core-spec')


def sdk_files(root):
    result = {}
    for pkg in PACKAGES:
        folder = root/'crates'/pkg
        for path in [folder, *folder.rglob('*')]:
            if path.is_symlink() or path.is_junction():
                raise ValueError('redirected SDK')
            if path.is_file():
                result[path.relative_to(root).as_posix()] = sha(path)
    return result


def diagnostic(doc, code, sdk, **sample):
    # Never serialize stderr, caller-provided strings, paths, or the full cache.
    statuses = ('PASS', 'REJECT', 'ERROR', 'UNKNOWN')
    codes = ('MUST_EXIT', 'UNKNOWN', 'TOOL_ERROR', 'STALE', 'ALLOC', 'PANIC')
    reasons = ('MACRO_CONTENT_MISMATCH', 'UNTRUSTED_SDK_PATH', 'UNTRUSTED_MACRO',
               'MIXED_SDK', 'INCOMPLETE_SDK', 'UNTRUSTED_PACKAGE', 'CARGO_CHECK')
    def label(value, allowed):
        return value if value in allowed else 'OTHER'

    data = doc if isinstance(doc, dict) else {}
    cache = data.get('cache')
    kind = ('missing' if 'cache' not in data else 'null' if cache is None else
            'object' if isinstance(cache, dict) else 'invalid')
    rows = data.get('diagnostics')
    issues = [[label(d.get('code'), codes), label(d.get('reason'), reasons)]
              for d in (rows if isinstance(rows, list) else [])
              if isinstance(d, dict) and d.get('severity') != 'warning']
    return dict(sample, sdk_sha256=sdk, exit=code, status=label(data.get('status'), statuses),
                diagnostics=issues, cache=kind, preview_top='preview_cache' in data,
                preview_nested=isinstance(cache, dict) and 'preview_cache' in cache)


def session(work, base, new):
    assert __debug__ and read('git','rev-parse',BASE+'^{tree}') == TREE
    assert read('git','rev-parse','v0.3.0^{commit}') == BASE
    compiler = setup(work)
    # Export once outside all measurements. Do not pair an older CLI with HEAD's SDK.
    sdk = work/'release-sdk'
    files = export(BASE, sdk, *('crates/'+pkg for pkg in PACKAGES))
    assert all('crates/'+p+'/'+f in files for p in PACKAGES for f in ('Cargo.toml','src/lib.rs'))
    sdk_hash = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    report = work/'report'
    versions = {'B': (base, 'v0.3'), 'C': (new, 'v0.4')}
    def pins():
        return {name: sha(prefix/('cargo-core'+EXE)) for name, (prefix, _) in versions.items()}
    locked = pins()
    (report/'host.json').write_text(json.dumps(dict(host=host(work), cli=locked,
          observer=sha(compiler), scripts=sha(Path(__file__)), release=BASE,
          sdk_sha256=sdk_hash, sdk_files=files)))
    expected = {}

    def prepare(parent, scene):
        shutil.copytree(sdk/'crates', parent/'crates', symlinks=True)
        assert sdk_files(parent) == files, 'SDK copy mismatch'
        cwd = parent/'examples/measure'
        crate(cwd, 'meter', parent/'crates', SCENES[scene][0])
        return cwd

    def sample(cwd, group, scene, mode, side, pair, prime=False):
        assert sdk_files(cwd.parents[1]) == files, 'SDK changed before check'
        prefix, rules = versions[side]
        home = cwd.parents[1]/('home-'+side)
        target = cwd.parents[1]/('target-'+side)
        env = environment(work, home, target, prefix, compiler)
        args = ['cargo', 'core', 'check', '--rules', rules, '--schema', 'core.agent.v2', '--stats', '--json']
        if side == 'C':
            args.append('--preview-stats')
        if mode == 'native' and not prime:
            args.append('--cold')
        if mode == 'cold':
            assert not target.exists() and not list(home.glob('.core-s-*'))
        log = work/'units'
        log.write_bytes(b'')
        start = time.perf_counter_ns()
        result = doc = None
        try:
            result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=300)
            ms = (time.perf_counter_ns()-start)/1e6
            doc = json.loads(result.stdout)
        finally:
            row = diagnostic(doc, None if result is None else result.returncode, sdk_hash,
                             group=group, scene=scene, mode=mode, side=side, pair=pair, prime=prime)
            with (report/'diagnostics.jsonl').open('a', encoding='utf8') as out:
                print(json.dumps(row, sort_keys=True), file=out)
        assert sdk_files(cwd.parents[1]) == files, 'SDK changed during check'
        assert row['cache'] == 'object', 'missing stats object; see diagnostics.jsonl'
        errors = [d for d in doc['diagnostics'] if d['severity'] != 'warning']
        cache = doc['cache']
        assert 'preview_cache' not in cache and ('preview_cache' in doc) == (side=='C')
        stages = doc.get('preview_cache', [])
        advice = cache['advice']
        operations = [e.get('available_operations') for e in errors]
        units = Counter(l.split()[1] for l in log.read_text().splitlines())
        record = dict(group=group, mode=mode, scene=scene, prime=prime, side=side, pair=pair, ms=ms,
                      status=doc['status'], exit=result.returncode, units=units, advice=advice,
                      stages=stages, operations=operations, executed=cache['executed'], reused=cache['reused'],
                      pool_bytes=content(home), target_bytes=content(target))
        with (report/'pairs.jsonl').open('a') as out:
            print(json.dumps(record), file=out)
        count = SCENES[scene][1]
        assert result.returncode == int(scene!='pass') and advice['cargo_checks'] == count
        assert len(errors) == int(scene!='pass') and advice['adapter_builds'] == 0
        if errors:
            assert errors[0]['code']=='MUST_EXIT' and len(operations[0]) == count
            assert errors[0]['operations_status']=='complete'
        else:
            assert (not cache['executed']) == (mode.startswith('hot') and not prime)
            assert not stages
        assert expected.setdefault(scene, operations) == operations
        if count==0:
            assert not list(home.glob('.core-s-*')) and not advice['attempts']
            if mode.startswith('hot') and not prime:
                assert set(units) <= {'___'}
        if side=='C' and count:
            assert len(stages)==count
            assert all(s['deps']==s['fresh']==8 and s['business']==1 for s in stages), stages
            if mode != 'cold' and not prime:
                assert all(s['source']=='hit' for s in stages) and set(units)<={'___','meter'}
                assert units['meter']==count
        assert not list(cwd.parent.glob('.core-preview-*'))
        return ms

    def verify_pins():
        assert pins() == locked and sdk_files(sdk) == files

    return prepare, sample, verify_pins


def run(work, base, new):
    prepare, sample, verify_pins = session(work, base, new)
    report = work/'report'
    summary = {}
    workloads = [(mode,scene) for mode in ('cold','native','hot') for scene in SCENES]+[('hot2','pass')]
    for group,(mode,scene) in enumerate(workloads):
        values={'B':[], 'C':[]}
        with tempfile.TemporaryDirectory(dir=work) as temp:
            root=Path(temp)
            if mode.startswith('hot'):
                cwd=prepare(root, scene)
                for side in 'CB' if mode=='hot2' else 'BC':
                    sample(cwd,group,scene,mode,side,-1,True)
            for i in range(9):
                with tempfile.TemporaryDirectory(dir=root) as td:
                    if not mode.startswith('hot'):
                        cwd=prepare(Path(td),scene)
                    order='CB' if (group+i+int(mode=='hot2'))%2 else 'BC'
                    for side in order:
                        if mode=='native':
                            sample(cwd,group,scene,mode,side,i,True)
                        values[side].append(sample(cwd,group,scene,mode,side,i))
        a,b=map(median,values.values())
        if mode=='cold':
            ok=b<=1.2*a+250
        elif scene in ('one','two'):
            ok=(b<=.6*a if mode=='native' else b<=.5*a and b<=(2000 if scene=='one' else 3200))
        elif scene=='pass' and mode.startswith('hot'):
            ok=not (b>1.2*a and b-a>100)
        else:
            ok=b<=1.2*a+100
        key=mode+'-'+scene
        summary[key]=dict(b=a,c=b,drop=1-b/a,ok=ok,values=values)
        print(key,round(a,2),round(b,2),ok,flush=True)
        (report/'summary.json').write_text(json.dumps(summary, indent=2))
        verify_pins()
        if key=='hot2-pass':
            assert ok or summary['hot-pass']['ok'], 'HOLD: successive PASS regressions'
        elif key!='hot-pass':
            assert ok, 'HOLD: '+key


if __name__ == '__main__':
    run(*(Path(a).resolve() for a in sys.argv[1:4]))
