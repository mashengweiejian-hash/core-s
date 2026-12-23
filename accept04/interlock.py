"""Stop this run's native post-lock subtree if a peer has failed a step.
The workflow token is confined to the status request, never the tested CLI.
"""
from common import *
import serial

BAD = {'failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale'}


def failed(jobs):
    if len(jobs) != 3 or any(job['head_sha'] != CODE for job in jobs):
        raise ValueError('unexpected run identity')
    return any(job['conclusion'] in BAD or any(step['conclusion'] in BAD
               for step in job.get('steps', [])) for job in jobs)


def run():
    token = os.environ.pop('GH_TOKEN')
    api = 'repos/' + os.environ['GITHUB_REPOSITORY'] + '/actions/runs/' + RUN + '/jobs'
    next_poll = 0
    failures = 0

    def stopped():
        nonlocal next_poll, failures
        if time.monotonic() < next_poll:
            return False
        # At most 2x240 routine calls per hour across the whole job matrix.
        next_poll = time.monotonic() + 15
        try:
            r = subprocess.run(['gh', 'api', api], capture_output=True, timeout=8,
                               env=dict(os.environ, GH_TOKEN=token))
        except subprocess.TimeoutExpired:
            r = None
        if r is None or r.returncode:
            failures += 1
            note('status-unavailable', consecutive=failures)
            if failures >= 3:
                raise RuntimeError('interlock unavailable')
            return False
        failures = 0
        if failed(json.loads(r.stdout)['jobs']):
            note('peer-stop')
            return True
        return False

    step = ['post', [sys.executable, '-Bu', str(HERE/'runner.py'), 'post']]
    try:
        serial.dispatch(TMP/'watch', [step], ROOT, env=os.environ.copy(), stopped=stopped)
    finally:
        for name in ('phases.jsonl','cleanup.jsonl'):
            f = TMP/'watch'/name
            if f.is_file():
                shutil.copyfile(f, OUT/('watch-'+name))


if __name__ == '__main__':
    from collect import writing
    with writing():
        try:
            run()
        except Exception as exc:
            fail(exc)
