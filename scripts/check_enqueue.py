"""Offline M3/M4 Cargo and Git checks. Uses only temporary copies of public inputs."""
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from check_diff import BROKER, Lab, ROOT, assert_unchanged, files

F = ROOT / 'crates/core-engine/tests/fixtures/capacity'
CHAIN = ['meter::enqueue', 'meter::emit::<meter::Buffer>',
         '<meter::Buffer as meter::Sink>::put', '::std::vec::Vec::push',
         'growth len=0 capacity=0 items=1']


def check_lazy(repo, src, git, invoke):
    """Only the terminal operation changes. The callback body and both callers stay fixed."""
    lazy = b"""fn allocate(x: u8) -> bool {
    let _heap = Box::new(x);
    true
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn scan(xs: &[u8]) {
    let _ = xs.iter().map(|x| allocate(*x));
}

pub fn direct(xs: &[u8]) { scan(xs); }
pub fn outer(xs: &[u8]) { direct(xs); }
"""
    consumed = lazy.replace(b'allocate(*x));', b'allocate(*x)).any(|b| b);')
    assert lazy != consumed and consumed.replace(b'.any(|b| b)', b'') == lazy
    root = 'meter::scan'
    callers = {'meter::direct': ['meter::direct', root],
               'meter::outer': ['meter::outer', 'meter::direct', root]}
    trace = [root, 'meter::allocate', '::std::boxed::Box::new', 'xs.len Greater 0', 'iter: first']
    problem = dict(symbol=root, code='ALLOC', reason='EXPLICIT_HEAP_REQUEST', path=trace)
    versions = []
    for label, body, rc in [('lazy', lazy, 0), ('consume', consumed, 1), ('restore', lazy, 0)]:
        src.write_bytes(body)
        git('add', 'examples/starter/src/lib.rs')
        git('commit', '-qm', label)
        versions.append(git('rev-parse', 'HEAD'))
        result = invoke('check', rc=rc)
        assert result['coverage']['roots'] == 1
        assert result['status'] == ('REJECT' if rc else 'PASS')
        issues = [{k: d[k] for k in problem} for d in result['diagnostics'] if d['severity'] != 'warning']
        assert issues == ([problem] if rc else []), issues
        print('iterator', label, result['status'], rc, flush=True)

    project = runpy.run_path(str(BROKER))['diff_projection']
    # Compare against the original as well as the immediately preceding revision.
    for before, after, rc in [(0, 1, 1), (0, 2, 0), (1, 2, 0)]:
        ids = [versions[before], versions[after]]
        prior = files(repo)
        doc = invoke('diff', '--base', ids[0], '--head', ids[1], rc=rc)
        assert_unchanged(prior, files(repo), rc)
        public = project(doc, ids, {'symbols': set()}, rc, 'v0.6')
        assert not public['changes'] and not public['l2_executed']
        assert doc['graph_complete'] and not doc['incomplete'], doc['incomplete']
        entry, = doc['records']
        assert entry['regressions'] == (['VERIFIED_TO_REJECT'] if rc else [])
        assert entry['additions'] == (['VERIFIED'] if before == 1 else [])
        assert not entry['review']
        for side, key, rev in [('base', 'before', before), ('head', 'after', after)]:
            assert doc[side]['diagnostics'] == ([problem] if rev == 1 else []), doc[side]['diagnostics']
            assert entry[key]['symbol'] == root and not entry[key]['behavior']['executed']
            assert entry[key]['evidence'] == ('violation' if rev == 1 else 'verified')
            assert len(entry['impact']) == len(callers)
            assert {item['symbol']: item[side] for item in entry['impact']} == callers
        print('iterator diff', before, after, rc, doc['status'], 'unchanged working tree', flush=True)


def main(temp):
    lab = Lab(temp / 'lab', Path(shutil.which('cargo-core')))
    repo = lab.work / 'repo'
    app = repo / 'examples/starter'
    shutil.copytree(ROOT / 'examples/starter', app, ignore=shutil.ignore_patterns('target'))
    src = app / 'src/lib.rs'
    env = dict(lab.env, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.check_output(
            ['git', '-c', 'core.autocrlf=false', '-c', 'user.name=Fixture',
             '-c', 'gc.auto=0', '-c', 'maintenance.auto=false',
             '-c', 'user.email=fixture@example.invalid', *args],
            cwd=repo, env=env, text=True).strip()

    def invoke(*args, rc):
        p = subprocess.run([lab.cli, *args, '--rules', 'v0.6', '--json'],
                           cwd=app, env=env, capture_output=True, timeout=90)
        assert p.returncode == rc, (args, p.returncode, p.stdout[-500:], p.stderr[-200:])
        return json.loads(p.stdout)

    git('init', '-q')
    git('add', '-A')
    commits = []
    for name, rc in [('enqueue', 0), ('unguarded', 1), ('enqueue', 0),
                     ('dynamic-helper', 2), ('enqueue', 0)]:
        src.write_bytes((F / name / 'input.rs').read_bytes())
        git('add', 'examples/starter/src/lib.rs')
        git('commit', '-qm', name)
        commits.append(git('rev-parse', 'HEAD'))
        result = invoke('check', rc=rc)
        assert result['coverage']['roots'] == 1
        assert result['status'] == ['PASS', 'REJECT', 'UNKNOWN'][rc]
        issues = [d for d in result['diagnostics'] if d['severity'] != 'warning']
        assert len(issues) == int(rc != 0), issues
        if rc:
            issue, = issues
            assert issue['symbol'] == 'meter::enqueue'
            if rc == 1:
                assert issue['code'] == 'ALLOC' and issue['path'] == CHAIN
            else:
                assert issue['code'] == 'UNKNOWN' and issue['reason'] == 'UNSUPPORTED_SIGNATURE'
                assert issue['path'] == ['meter::enqueue', 'meter::emit']
        print(name, result['status'], rc, flush=True)

    # Exercise field-directed typing through a real macro and Cargo binding.
    with src.open('ab') as out:
        out.write(b"""
#[core_contracts::contract(no_alloc, no_panic)]
pub fn empty_buffer() {
    let mut dst = Buffer { bytes: vec![] };
    if enqueue(&mut dst, 7) { panic!() }
}
""")
    extra = invoke('check', rc=0)
    assert extra['coverage']['roots'] == 2 and extra['status'] == 'PASS'
    src.write_bytes((F / 'enqueue/input.rs').read_bytes())

    for index, rc in [(1, 1), (2, 0)]:
        prior = files(repo)
        doc = invoke('diff', '--base', commits[0], '--head', commits[index], rc=rc)
        assert_unchanged(prior, files(repo), rc)
        project = runpy.run_path(str(BROKER))['diff_projection']
        public = project(doc, [commits[0], commits[index]], {'symbols': set()}, rc, 'v0.6')
        assert not any(value in json.dumps(public) for value in CHAIN)
        entry, = doc['records']
        assert entry['before']['symbol'] == entry['after']['symbol'] == 'meter::enqueue'
        assert entry['before']['evidence'] == 'verified'
        assert entry['after']['evidence'] == ('violation' if rc else 'verified')
        assert not doc['incomplete'] and not doc['base']['diagnostics'], doc['incomplete']
        if rc:
            assert 'VERIFIED_TO_REJECT' in entry['regressions']
            issue, = doc['head']['diagnostics']
            assert issue['code'] == 'ALLOC' and issue['path'] == CHAIN
            print(' -> '.join(issue['path']), flush=True)
        else:
            assert not entry['regressions'] and not doc['head']['diagnostics']
        print('diff', rc, doc['status'], 'unchanged working tree', flush=True)

    start = time.monotonic()
    check_lazy(repo, src, git, invoke)
    print('iterator Cargo and Git seconds', round(time.monotonic() - start, 3), flush=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder).resolve())
