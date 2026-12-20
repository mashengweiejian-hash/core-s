"""Public protocol regression. All mutations stay in Lab copies."""
import json
from pathlib import Path
import shutil
import sys

from pairs import Lab, ROOT, prepare, sha
from preview_binding import SUBSTITUTION, binding, check, proof

HERE = Path(__file__).resolve().parent
SUBJECT = 'meter::spend'
DUP = 'ADAPTER_DUPLICATE_KEY'
MODES = ('reference', 'invariant')
STARTER = '''
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
const SUBJECT: &str = "meter::spend";
const DOMAIN: &str = "[0,1,2,4]";
const FIELD_NAME: &str = "meter";
fn reset() -> Meter { Meter { remaining: 3 } }
fn read(m: &Meter) -> u8 { m.remaining }
fn apply(m: &mut Meter, n: u64) -> u8 { (SPEND.2)(m,n as u8).err().unwrap_or(0) }
'''
INVOICE = '''
use invoice_import::ledger::{__CORE_ENTRY_debit_invoice as DEBIT, Balance};
const SUBJECT: &str = "invoice_import::ledger::debit";
const DOMAIN: &str = "[0,1,2,4,4294967295]";
const FIELD_NAME: &str = "balance";
fn reset() -> Balance { Balance { cents: 3 } }
fn read(b: &Balance) -> u32 { b.cents }
fn apply(b: &mut Balance, n: u64) -> u8 { (DEBIT.2)(b,n as u32).err().unwrap_or(0) }
'''
# Public starter projection. A fixed capacity must never shadow the live field.
DRIVE = '''
#[path = "runtime/adapter.rs"]
mod adapter;
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
fn main() {
    let calls = std::cell::Cell::new(0);
    adapter::drive(
        &[(SPEND.1, &[&[0, 1, 2, 4]])],
        &[],
        || Meter { remaining: 3 },
        |s| {
            let i = calls.get();
            calls.set(i + 1);
            let second = if FAULT { "meter" } else { "cap" };
            vec![("meter", s.remaining.to_string()), (second, "3".into())]
        },
        |m, _, a| ((SPEND.2)(m, a[0] as u8).err().unwrap_or(0).into(), vec![]),
    );
}
'''


def raw(prefix, fault):
    # The adversarial target never calls the SDK writer.
    return prefix + f'const FAULT: &str = "{fault}";\n' + (HERE/'raw_frames.rs').read_text()


def bind(x, manifest, mode, source):
    tests = x.app/'tests'
    (tests/'core_verify.rs').write_text(source, newline='\n')
    decl = binding(tests, mode)
    if manifest == x.manifest:
        base = x.original + SUBSTITUTION
    else:
        base = (ROOT/'examples/starter/Cargo.toml').read_text()
        decl = (decl.replace('invoice_import::ledger::debit', SUBJECT)
                .replace('debit_invoice', 'use_units').replace('invoice-import', 'meter')
                .replace('unchanged (balance)', 'unchanged (meter)'))
    manifest.write_text(base + decl, newline='\n')


def expect(x, mode, label, status, *, reason=None, replay=None):
    args = ['replay', replay] if replay else ['verify', SUBJECT, '--seed', '7']
    if mode == 'invariant' and not replay:
        args.extend(['--mode', mode])
    code, body = x.call(*args)
    z = body['l2']
    row = dict(mode=mode, operation=args[0], status=body['status'], l2=z['status'],
               reason=z.get('reason'), exit=code, l1=body['l1']['status'],
               evidence=body['roots'][SUBJECT]['evidence'])
    x.record(label, **row)
    assert row['l1']=='PASS' and row['evidence']=='verified' and not body['waived'], row
    assert body['status']==z['status']==status, row
    assert code=={'BOUNDED_PASS':0, 'COUNTEREXAMPLE':1, 'UNKNOWN':2}[status], row
    if status == 'UNKNOWN':
        assert reason and z['reason']==reason and not {'counterexample','ce_id','evidence','reproduced'} & z.keys(), row
    elif replay:
        assert z['ce_id']==replay and z['reproduced']==(code==1)
    elif code == 1:
        ce = z['counterexample']
        assert ce['minimal']['sequence']==[{'op':0,'args':[4]}]
        assert 'unchanged' in ce['minimal']['failure']['root']['rule']
        assert ce['shrink']['confirmed'] and ce['shrink']['shortlex_minimum']
    return z


def starter(x):
    app = prepare(x, 'starter')
    manifest, src = app/'Cargo.toml', app/'src/lib.rs'
    clean = src.read_text()
    broken = clean.replace('return Err(1);', 'meter.remaining = 0; return Err(1);')
    assert clean != broken
    for mode in MODES:
        # Same adapter/ID across the whole replay sequence. Change only business code.
        bind(x, manifest, mode, raw(STARTER, 'replay'))
        src.write_text(clean, newline='\n')
        expect(x, mode, 'valid', 'BOUNDED_PASS')
        src.write_text(broken, newline='\n')
        ce = expect(x, mode, 'mutation', 'COUNTEREXAMPLE')['ce_id']
        expect(x, mode, 'reproduced', 'COUNTEREXAMPLE', replay=ce)
        src.write_text(broken.replace('Err(1)', 'Err(9)'), newline='\n')
        expect(x, mode, 'bad-replay-frame', 'UNKNOWN', reason=DUP, replay=ce)
        src.write_text(clean, newline='\n')
        # Preserve the canonical ID under a last-key-wins decoder. The strict
        # decoder must still reject the stored object before using its contents.
        [record] = (app/'target/core/v1').glob('*/counterexamples/'+ce+'.json')
        saved = record.read_bytes()
        forged = saved.replace(b'"op":0', b'"op":1,"op":0', 1)
        assert saved!=forged and json.loads(saved)==json.loads(forged)
        try:
            record.write_bytes(forged)
            expect(x, mode, 'bad-record', 'UNKNOWN', reason='INVALID_RECORD', replay=ce)
        finally:
            record.write_bytes(saved)
        expect(x, mode, 'repaired', 'BOUNDED_PASS', replay=ce)
        faults = ['header','nested','late','actual','hide','reverse','escape']
        if mode == 'invariant':
            faults.append('reset')
        for fault in faults:
            src.write_text(broken if fault in ('hide','reverse','escape') else clean, newline='\n')
            bind(x, manifest, mode, raw(STARTER, fault))
            expect(x, mode, fault, 'UNKNOWN', reason=DUP)
        assert record.read_bytes()==saved

    runtime = app/'tests/runtime'
    runtime.mkdir()
    shutil.copyfile(ROOT/'crates/core-verify/src/adapter.rs', runtime/'adapter.rs')
    src.write_text(broken, newline='\n')
    for label, predicate in [('unique','false'),('collision','true'),('before','i == 1'),('after','i == 2')]:
        bind(x, manifest, 'invariant', DRIVE.replace('FAULT', predicate))
        if label=='unique':
            z = expect(x, 'invariant', 'writer-'+label, 'COUNTEREXAMPLE')
            row = z['counterexample']['minimal']['failure']['observation']
            assert (row['before']['meter'],row['actual']['code'],row['after']['meter'])==(3,1,0)
        else:
            # The writer stops before emitting the first ambiguous frame.
            expect(x, 'invariant', 'writer-'+label, 'UNKNOWN', reason='ADAPTER_TRUNCATED')


def previews(x):
    src = x.app/'src/ledger.rs'
    broken = src.read_text().replace('{\n    amount\n}', '{\n    let _ = Box::new(amount);\n    amount\n}')
    broken += '\n#[core_contracts::contract(no_alloc, no_panic)]\npub fn exact(amount:u32)->u32{amount}\n'
    src.write_text(broken, newline='\n')
    for mode in MODES:
        for fault in ('none','nested','actual'):
            bind(x, x.manifest, mode, raw(INVOICE, fault))
            doc, diag = check(x)
            assert doc['cache']['advice']['adapter_builds']==1
            if fault=='none':
                proof(diag,mode)
            else:
                assert diag['operations_status']=='incomplete' and diag['operations_error']=='L2_INCOMPLETE'
                assert diag['available_operations']==[] and doc['suggestions']['status']=='incomplete'
                assert not doc['cache']['advice']['counterexamples']
            x.record('preview-'+fault, mode=mode, l1=diag['code'], status=diag['operations_status'],
                     reason=diag.get('operations_error'), offers=len(diag['available_operations']))
    assert not list((x.app/'target').rglob('counterexamples'))


def run(x):
    x.install(x.grants())
    original = x.app
    starter(x)
    x.app = original
    previews(x)
    x.record('public-frames-complete', binary=sha(x.cli.read_bytes()))


if __name__ == '__main__':
    run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
