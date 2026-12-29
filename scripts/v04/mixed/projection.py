"""M2 reference projection. Local CLI bytes and visibility policy stay on the trusted side."""
import json

STATES = ('verified', 'trusted_boundary', 'unknown', 'violation')


def project(body, allowed, boundary_ids):
    if (body.get('schema') != 'core.agent.v3' or body.get('command') != 'check'
            or body.get('rules') != 'v0.8'
            or type(allowed) is not frozenset or type(boundary_ids) is not frozenset
            or body.get('coverage', {}).get('complete') is not True
            or body.get('workspace_status') != body.get('status')
            or set(body) - set('schema command rules snapshot status coverage diagnostics pending_l2 inventory '
                               'roots workspace_status suggestions strict_exit_code effective_exit_code waived waiver_reasons cache'.split())):
        raise ValueError('private')
    roots = {}
    for symbol in sorted(allowed):
        row = body['roots'][symbol]
        state = row['evidence']
        deps = {b['id'] for b in row['boundaries']}
        if (state not in STATES or (state == 'verified' and deps)
                or (state == 'trusted_boundary' and not deps)):
            raise ValueError('evidence')
        roots[symbol] = dict(evidence=state, boundaries=sorted(deps & boundary_ids),
                             restricted=not deps.issubset(boundary_ids))
    return json.dumps(dict(schema='core.public.v3', scope='permitted_subset', roots=roots,
                           R=len(roots), V=sum(r['evidence']=='verified' for r in roots.values())),
                      sort_keys=True, separators=(',', ':')).encode()
