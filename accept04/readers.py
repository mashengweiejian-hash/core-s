"""Two public CLI readers. Always preserve both sanitized observations before adjudication."""
import hashlib
import json
import subprocess
import time

FLAGS = ('check', '--rules', 'v0.4', '--json', '--stats', '--preview-stats', '--schema', 'core.agent.v2')


def digest(buf):
    return hashlib.sha256(buf).hexdigest()


def decode(data):
    try:
        doc = json.loads(data)
    except (UnicodeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def observation(reader, flags, start, end, rc, raw, stderr, failure):
    doc = decode(raw)
    stats = doc.get('preview_cache')
    entries = stats if isinstance(stats, list) else []
    sources = [s.get('source') if type(s) is dict else None for s in entries]
    allowed = ('hit', 'built', 'unsupported', 'unavailable', 'off')
    diagnostics = doc.get('diagnostics')
    errors = [d for d in diagnostics if isinstance(d, dict) and d.get('severity') != 'warning'] if isinstance(diagnostics, list) else []
    # No raw message, paths, stderr or business symbols.
    return dict(reader=reader, flags=list(flags), started_ns=start, finished_ns=end, rc=rc,
                transport=failure, raw=digest(raw), stderr=digest(stderr),
                source=[s if s in allowed else 'other' for s in sources],
                status=doc.get('status') if doc.get('status') in ('REJECT','ERROR','UNKNOWN','PASS') else 'other',
                reason=['PREVIEW_STATS' if d.get('reason') == 'PREVIEW_STATS' else
                        d.get('code') if d.get('code') in ('ALLOC','PANIC','MUST_EXIT','TOOL_ERROR') else 'other'
                        for d in errors])


def concurrent_readers(site, ref, audit):
    # Only the native target changes. The home, pool, SDK, fixture and policy stay identical.
    targets = (site.target, site.root / 'second')
    pending = []
    overlap = False
    try:
        for target in targets:
            proc = subprocess.Popen([site.cli, *FLAGS], cwd=site.work,
                                    env=site.env | {'CARGO_TARGET_DIR': str(target)},
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            pending.append((proc, time.monotonic_ns()))
        overlap = all(p.poll() is None for p, _ in pending)
        replies = []
        for proc, start in pending:
            failure = None
            try:
                raw, err = proc.communicate(timeout=max(0, 300-(time.monotonic_ns()-start)/1e9))
            except subprocess.TimeoutExpired:
                failure = 'timeout'
                proc.kill()
                raw, err = proc.communicate()
            replies.append((proc.returncode, raw, err, start, time.monotonic_ns(), failure))
    finally:
        for proc, _ in pending:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    for idx, (rc, raw, err, start, end, failure) in enumerate(replies):
        audit('concurrent-reader', overlap=overlap,
              **observation(idx, FLAGS, start, end, rc, raw, err, failure))
    assert overlap and len(replies) == 2
    for rc, raw, _, _, _, failure in replies:
        assert not failure and rc == 1
        doc = json.loads(raw)
        errors = [d for d in doc['diagnostics'] if d['severity'] != 'warning']
        assert (doc['status'], errors) == ref
        assert [s['source'] for s in doc['preview_cache']] == ['hit']
        assert 'reused' in doc['cache'] and 'preview_cache' not in doc['cache']
    assert not list(site.work.parent.glob('.core-preview-*'))
