"""Public line-protocol controls. Only modify copies of the public starter and invoice fixtures."""
from pathlib import Path
import sys

from duplicate_keys import (INVOICE, MODES, STARTER, bind, check, expect, proof, raw)
from pairs import Lab, prepare, sha

EXTRA = 'ADAPTER_EXTRA_OUTPUT'
# Send the malformed frame only after the corresponding request. This fixes
# its boundary even when pipe writes are split or coalesced by the OS.
MALFORMED = {'after-header': 0, 'after-reply': 1}
TRUNCATED = 'ADAPTER_TRUNCATED'
REPLY = '        println!("[{}]", rows.join(","));'
DOUBLE = r'''        let live = format!("[{}]", rows.join(","));
        if rows.len() == 1 && live.contains(r#""actual":{"code":1}"#)
            && live.contains(r#""before":{"meter":3},"after":{"meter":0}"#) {
            let stale = live.replace(r#""after":{"meter":0}"#, r#""after":{"meter":3}"#);
            let bytes = format!("{stale}\n{live}\n");
            io::stdout().lock().write_all(bytes.as_bytes()).unwrap();
        } else {
            println!("{live}");
        }'''
TAILS = {
    'extra-line': r'println!("[]");',
    'blank': r'println!();',
    'space': r'print!(" ");',
    'partial': r'print!("[");',
    'delayed': r'std::thread::sleep(std::time::Duration::from_millis(20)); print!("x");',
    'nonzero': r'std::process::exit(6);',
    'no-eof': r'std::thread::sleep(std::time::Duration::from_secs(5));',
}


def fixture(prefix, label):
    text = raw(prefix, 'paired')
    assert text.count(REPLY) == text.count('println!("{header}");') == 1
    if label in TAILS:
        # This output is impossible until the checker has closed its input.
        return text.rstrip()[:-1] + '    ' + TAILS[label] + '\n}\n'
    if label == 'cut-header':
        return text.replace('println!("{header}");', 'print!("{header}"); return;')
    if label == 'cut-reply':
        return text.replace(REPLY, '        print!("[{}]", rows.join(",")); return;')
    if label in MALFORMED:
        prefix = '        if line_no == %d { print!("["); }' % MALFORMED[label]
        return text.replace(REPLY, prefix + '\n' + REPLY)
    if label == 'double':
        return text.replace(REPLY, DOUBLE)
    assert label == 'valid'
    return text


def starter(x):
    app = prepare(x, 'starter')
    src = app/'src/lib.rs'
    clean = src.read_text()
    assert clean.count('return Err(1);') == 1
    for mode in MODES:
        def business(n):
            body = f'meter.remaining = {n}; return Err(1);'
            src.write_text(clean if n is None else clean.replace('return Err(1);', body), newline='\n')

        bind(x, app/'Cargo.toml', mode, fixture(STARTER, 'double'))
        business(None)
        expect(x, mode, 'clean', 'BOUNDED_PASS')
        business(1)
        ce = expect(x, mode, 'detect', 'COUNTEREXAMPLE')['ce_id']
        [record] = (app/'target/core/v1').glob('*/counterexamples/'+ce+'.json')
        assert 'ce_'+sha(record.read_bytes()) == ce
        expect(x, mode, 'reproduce', 'COUNTEREXAMPLE', replay=ce)
        business(None)
        expect(x, mode, 'repair', 'BOUNDED_PASS', replay=ce)
        business(0)
        expect(x, mode, 'single-request-double-response', 'UNKNOWN', reason=EXTRA, replay=ce)
        assert 'ce_'+sha(record.read_bytes()) == ce
        business(None)
        reasons = {k:EXTRA for k in TAILS}
        reasons.update({'nonzero':'ADAPTER_EXIT', 'no-eof':'VERIFY_TIMEOUT',
                        'cut-header':TRUNCATED, 'cut-reply':TRUNCATED})
        reasons.update(dict.fromkeys(MALFORMED, 'ADAPTER_JSON'))
        def published():
            return {f.relative_to(app): sha(f.read_bytes()) for f in
                    (app/'target/core/v1').glob('*/counterexamples/*.json')}
        existing = published()
        for label, reason in reasons.items():
            bind(x, app/'Cargo.toml', mode, fixture(STARTER,label))
            expect(x, mode, label, 'UNKNOWN', reason=reason)
            assert published() == existing
        business(1)
        bind(x, app/'Cargo.toml', mode, fixture(STARTER,'partial'))
        expect(x, mode, 'no-published-ce', 'UNKNOWN', reason=EXTRA)
        assert published() == existing


def previews(x):
    src = x.app/'src/ledger.rs'
    broken = src.read_text().replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}')
    broken += '\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn exact(amount:u32)->u32{amount}\n'
    src.write_text(broken, newline='\n')
    for mode in MODES:
        for label in ('valid','extra-line','delayed', *MALFORMED):
            bind(x,x.manifest,mode,fixture(INVOICE,label))
            doc, diag = check(x)
            assert doc['cache']['advice']['adapter_builds'] == 1
            if label == 'valid':
                proof(diag,mode)
            else:
                assert diag['operations_status']=='incomplete' and diag['operations_error']=='L2_INCOMPLETE'
                assert diag['available_operations']==[] and doc['suggestions']['status']=='incomplete'
            x.record('preview-'+label, mode=mode, status=diag['operations_status'],
                     reason=diag.get('operations_error'), offers=len(diag['available_operations']))
    assert not list((x.app/'target').rglob('counterexamples'))


def main(x):
    x.install(x.grants())
    original = x.app
    starter(x)
    x.app = original
    previews(x)
    x.record('eof-complete', binary=sha(x.cli.read_bytes()))


if __name__=='__main__':
    main(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
