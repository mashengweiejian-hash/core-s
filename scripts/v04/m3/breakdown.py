"""Record anonymous per-phase costs for the public mixed pilot only."""
from views import Lab,Path,sys,os,preview,ROOT
import json,subprocess,shutil

def summarize(path):
    phases=[]
    for line in path.read_bytes().splitlines():
        if line.startswith(b'@'):
            op,us=line.decode()[1:].split()
            phases.append(dict(phase=op,us=int(us),fresh=[],built=[]))
        else:
            event=json.loads(line)
            if event['reason']=='compiler-artifact':
                name=event['target']['name']
                phases[-1]['fresh' if event['fresh'] else 'built'].append(name)
    assert phases
    path.unlink()
    return phases

def run(x):
    x.install(x.grants())
    exe=x.work/('timer.exe' if os.name=='nt' else 'timer')
    subprocess.run(['rustc','--edition','2021',Path(__file__).with_name('observe.rs'),'-o',exe],check=True)
    path=x.work/'cargo.local'
    x.env.update(CARGO=str(exe),REAL_CARGO=str(Path(shutil.which('cargo')).absolute()),PHASE_FILE=str(path))
    record=x.record
    cold={}
    def timed(key,**data):
        stages=summarize(path)
        n=len(data['rows'])
        # The negative control between groups is observed independently.
        if len(stages)>2*n:
            record('discard',phases=stages[:-2*n])
            stages=stages[-2*n:]
        record(key,phases=stages,**data)
        assert [r['phase'] for r in stages]==['check','test']*n
        for row in stages:
            assert {'invoice_import','exchange_quote'}<=set(row['built'])
            if key.endswith('-on'):
                assert {'serde','serde_core','serde_json','core_spec','core_contracts'}<=set(row['fresh'])
                assert set(row['fresh']).isdisjoint({'core_verify','invoice_import','exchange_quote'})
            if row['phase']=='test':assert 'core_verify' in row['built']
        if key.endswith('-off'):
            cold[n]=data
        if key.endswith('-on'):
            assert cold[n]['ops']==data['ops']
            gain=1-data['elapsed']/cold[n]['elapsed']
            record('paired-trend',candidates=n,drop=gain)
            assert gain>=.30, (n,gain)
    x.record=timed
    preview(x)
    record('discard',phases=summarize(path))
if __name__=='__main__':run(Lab(Path(sys.argv[1]),Path(sys.argv[2])))
