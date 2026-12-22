"""Cross-host stop only for the explicitly armed, fresh controller run."""
import json
import os
import subprocess
from pathlib import Path

REPOSITORY = 'mashengweiejian-hash/core-s'
BRANCH = 'dev/v0.4-m4-6dd99b9-f'


def stop_run(request, run_id, commit):
    """Never cancel by repository, branch, or a latest-run lookup alone."""
    if not run_id.isdecimal() or str(int(run_id)) != run_id or not int(run_id):
        raise ValueError('run id')
    if len(commit) != 40 or not all(c in '0123456789abcdef' for c in commit):
        raise ValueError('commit id')
    api = 'repos/' + REPOSITORY + '/actions/runs/' + run_id
    run = request('GET', api)
    required = dict(id=int(run_id), head_sha=commit, head_branch=BRANCH, event='push',
                    path='.github/workflows/m4.yml', run_attempt=1)
    if (any(run.get(k) != v for k, v in required.items()) or
            any((run.get(k) or {}).get('full_name') != REPOSITORY for k in ('repository', 'head_repository'))):
        raise ValueError('wrong run')
    if run['status'] == 'completed':
        return 'already closed'
    if run['status'] not in ('queued', 'in_progress', 'pending', 'requested', 'waiting'):
        raise ValueError('unknown state')
    request('POST', api+'/cancel')
    return 'stop requested'


def request(method, path):
    r = subprocess.run(['gh','api','--hostname','github.com','--method',method,path],
                       capture_output=True, timeout=12, check=True)
    return json.loads(r.stdout) if method == 'GET' else None


def stop_once(folder, run, commit, *, call=request):
    if os.getenv('CORE_ARMED_RUN') != run + '/' + commit:
        raise RuntimeError('unarmed stop')
    state = Path(folder)/'peer-stop.json'
    try:
        stream = state.open('x', encoding='utf-8')
    except FileExistsError:
        return
    with stream:
        try:
            result = stop_run(call, run, commit)
        except Exception as exc:
            result = 'unconfirmed-' + type(exc).__name__
        print(json.dumps(dict(run=run, commit=commit, result=result)), file=stream, flush=True)
        print('PEER_STOP', result, flush=True)
