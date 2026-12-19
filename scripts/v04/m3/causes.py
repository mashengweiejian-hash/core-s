"""A missing receipt is strictly shorter than a write on Err. Never conflate them."""
from pairs import *
RUST=r'''
#[path="runtime/adapter.rs"] mod adapter;
use meter::{__CORE_ENTRY_use_units as SPEND, Meter};
fn main(){
 adapter::drive(&[(SPEND.1,&[&[0,1,4]])],&["on_ok:count:receipt:1","always:le:meter:cap","always:range:meter:0:3"],
 ||Meter{remaining:3,events:0},|s|vec![("meter",s.remaining.to_string()),("cap","3".into())],
 |m,_,a|{
    let before=m.events;
    let code=(SPEND.2)(m,a[0] as u8).err().unwrap_or(0);
    (code.into(),vec!["receipt";(m.events-before) as usize])
 });
}
'''

def run(x):
    lib=prepare(x,'starter')
    entry=lib/'src/lib.rs'
    test=lib/'tests/core_verify.rs'
    (test.parent/'runtime').mkdir()
    shutil.copy(ROOT/'crates/core-verify/src/adapter.rs',test.parent/'runtime/adapter.rs')
    test.write_text(RUST,newline='\n')
    src=entry.read_text().replace('pub remaining: u8,','pub remaining: u8, pub events: u8,')
    src=src.replace('    Ok(())','    meter.events = meter.events.saturating_add(1);\n    Ok(())')
    defect=src.replace('return Err(1);','if meter.remaining < 3 { meter.remaining = 1; } return Err(1);')
    defect=defect.replace('let next =','if amount == 0 {return Ok(());} let next =')
    entry.write_text(defect,newline='\n')
    check=['verify','meter::spend','--seed','2','--mode','invariant']
    rc,b=x.call(*check)
    assert rc==1 and b['status']=='COUNTEREXAMPLE', (rc,b['status'],b.get('l2',{}).get('reason'))
    z=b['l2']
    ce=z['counterexample']
    assert ce['shrink']['different_roots_skipped']>0 and ce['shrink']['shortlex_minimum']
    assert ce['minimal']['sequence']==[dict(op=0,args=[1]),dict(op=0,args=[4])]
    cause=ce['minimal']['failure']['root']
    assert cause['rule']=='on_err:unchanged:meter'
    key=z['ce_id']
    entry.write_text(defect.replace('Err(1)','Err(7)'),newline='\n')
    rc,b=x.call('replay',key)
    assert rc==1 and b['l2']['different_failure'] and not b['l2']['reproduced']
    entry.write_text(src,newline='\n')
    assert x.call('replay',key)[1]['status']=='BOUNDED_PASS'
    assert x.call(*check)[1]['status']=='BOUNDED_PASS'
    for what,change in [
        ('missing-count',RUST.replace('on_ok:count','on_ok:unexpected')),
        ('wrong-entry',RUST.replace('SPEND.1','"meter::another"')),
        ('unused',RUST.replace('on_ok:count:receipt:1','always:before_event:receipt:missing')),
    ]:
        test.write_text(change,newline='\n')
        code,b=x.call(*check)
        assert code==2 and b['l2']['status']=='UNKNOWN',what
    x.record('same-cause',steps=2,cause=cause,shrink=ce['shrink'],other=True,fixed=True)

if __name__=='__main__':run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
