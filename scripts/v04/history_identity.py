"""Independent G2 replay binding oracle for the three frozen 0.3.0 fixtures.

Parse only their checked, simple declarations. No checker import, live metadata,
CE output, or previously observed identity is an input to this calculation.
"""
import hashlib
import json
from pathlib import Path
import re

SUBJECTS = {
    'queue::cancel': ('pilot', 'atomic', 'atomic-fixed'),
    'queue::ack': ('pilot', 'duplicate', 'duplicate-fixed'),
    'latch::press': ('portability', 'two-causes', 'repaired'),
}


def digest(data):
    return hashlib.sha256(data.encode('utf8')).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def tag(value):
    return digest(canonical(value))


def read(path):
    return json.loads(Path(path).read_bytes())


def tokens(source):
    # Reproduce declaration token spelling for the tiny frozen input grammar.
    parts = re.findall(r'::|->|\w+|[^\s]', source)
    text = ' '.join(parts)
    return text.replace('( ', '(').replace(' )', ')').replace('[ ', '[').replace(' ]', ']')


def layout(files, library, folder):
    rows = []
    source = re.sub(r'//[^\n]*', '', files[folder+'src/lib.rs'])
    for module in re.findall(r'^pub mod (\w+);', source, re.M):
        add_layout(rows, library+'::'+module, files[folder+'src/'+module+'.rs'])
    add_layout(rows, library, source)
    return rows


def add_layout(rows, module, text):
    text = re.sub(r'//[^\n]*', '', text)
    aliases = {}
    for path in re.findall(r'^use ([\w:]+);', text, re.M):
        parts = path.split('::')
        assert parts[-1] not in aliases
        aliases[parts[-1]] = parts
    items = r'(?:#\[[^\]]+\]\s*)?(?:pub )?(?:(?:struct|enum) \w+\s*\{[^{}]+\}|const \w+:[^;]+;)'
    for item in re.finditer('^'+items, text, re.M):
        rows.append([module, tokens(item.group()), aliases])


def materials(work):
    frozen = read(work/'baseline.json')
    file = 'scripts/regression/projects.json'
    raw = (work/'source'/file).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == frozen['files'][file]
    files = json.loads(raw)
    bindings = {}
    for symbol in SUBJECTS:
        library, name = symbol.split('::')
        project = library+'-demo/'
        package = project+('queue/' if library == 'queue' else '')
        manifest = files[package+'Cargo.toml']
        assert re.search(r'^name = "'+library+r'"$', manifest, re.M)
        assert '[features]' not in manifest
        declarations = []
        if library == 'queue':
            declarations = layout(files, 'permit', project+'permit/')
        declarations += layout(files, library, package)
        source = files[package+'src/lib.rs']
        pattern = r'#\[core_contracts::contract\(([^]]*)\)\]\s*pub (fn '+name+r'\s*\([^{]*)\{'
        (attrs, signature), = re.findall(pattern, source)
        clauses = [tokens(line.strip().rstrip(',')) for line in attrs.splitlines() if line.strip()]
        contract = dict(no_alloc='no_alloc' in clauses, no_panic='no_panic' in clauses,
                        must_consume=re.findall(r'must_consume\((\w+)\)', attrs),
                        pending_l2=[c for c in clauses if c.startswith('ensures ')])
        assert len(contract['pending_l2']) == 2
        interface = tag([symbol, tag(declarations), tokens(signature), 'pub', contract, None])
        tests = package+'tests/'
        hashes = [[p[len(tests):], digest(files[p])] for p in sorted(files)
                  if p.startswith(tests) and p.endswith('.rs')]
        assert hashes
        bindings[symbol] = [symbol, interface, None, library, hashes, [], digest(files[project+'Cargo.lock'])]
    return bindings


def identities(bindings, version):
    selection = dict(features=[], package=None, target=None, profile='dev', rules=version)
    return {symbol: tag(parts+[selection]) for symbol, parts in bindings.items()}


def check_links(folder, identities_by_symbol):
    """Validate raw IDs and edges before the historical comparator tokenizes them."""
    files = {f.stem: read(f) for f in folder.glob('ce_*.json')}
    assert len(files) == len(SUBJECTS)
    seen = set()
    receipts = {}
    for symbol, (group, label, repaired) in SUBJECTS.items():
        runs = read(folder/(group+'.json'))['runs']
        verify = runs[label]['response']['l2']
        key = verify['ce_id']
        saved = files[key]
        assert key == 'ce_'+tag(saved)
        assert saved == verify['counterexample'] and saved['symbol'] == symbol
        assert saved['identity'] == identities_by_symbol[symbol]
        assert verify['snapshot'] == saved['snapshot']
        if label == 'atomic':
            repeat = runs['same-seed']['response']['l2']
            assert repeat['ce_id'] == key and repeat['counterexample'] == saved
        for site, reproduced in [(label+'-before', True), (repaired, False)]:
            call = runs[site]
            reply = call['response']['l2']
            assert call['argv'] == ['replay', key] and reply['ce_id'] == key
            assert reply['origin_snapshot'] == saved['snapshot']
            assert reply['reproduced'] is reproduced and not reply['different_failure']
            assert reply['sequence'] == saved['minimal']['sequence']
            assert reply['original_root'] == saved['minimal']['failure']['root']
        seen.add(key)
        receipts[symbol] = dict(ce_id=key, identity=saved['identity'], reproduced=True, repaired=True)
    assert seen == set(files)
    return receipts
