"""Offline M3 Cargo and Git checks. Uses only temporary copies of public inputs."""
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import tempfile

from check_diff import BROKER, Lab, ROOT, files

F = ROOT / 'crates/core-engine/tests/fixtures/capacity'
CHAIN = ['meter::enqueue', 'meter::emit::<meter::Buffer>',
         '<meter::Buffer as meter::Sink>::put', '::std::vec::Vec::push',
         'growth len=0 capacity=0 items=1']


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
        assert prior == files(repo)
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


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder).resolve())
