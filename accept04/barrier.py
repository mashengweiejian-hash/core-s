"""Only this process receives a read-only Actions token. Never print redirects or API errors."""
from common import *
import io,zipfile,secrets
from design import generate,LAYOUT
SECRET=TMP/'sealed-material' # only exists on the independent keeper
def fetch(name,entry):
    base='repos/'+os.environ['GITHUB_REPOSITORY']+'/actions/'
    def api(s):
        r=subprocess.run(['gh','api',base+s],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60)
        if r.returncode:raise RuntimeError('artifact API unavailable')
        return r.stdout
    end=time.monotonic()+7200
    while time.monotonic()<end:
        results=json.loads(api('runs/'+RUN+'/artifacts?per_page=100'))['artifacts']
        found=[x for x in results if x['name']==name]
        if found:break
        time.sleep(18)
    else:raise TimeoutError
    [item]=found
    assert item['workflow_run']['head_sha']==CODE and not item['expired']
    buf=api('artifacts/'+str(item['id'])+'/zip')
    assert item['digest']=='sha256:'+sha(buf)
    with zipfile.ZipFile(io.BytesIO(buf)) as z:
        assert z.namelist()==[entry+'.json']
        v=json.loads(z.read(entry+'.json'))
    assert v['context']==context()
    save(OUT/'received'/(name+'.json'),v)
    note('received-'+name,archive_sha=sha(buf),body=sha(encode(v)))
    return v

def apple():
    # A single receipt commit on an isolated transport ref. No ref is checked out or executed.
    import base64, re
    branch=os.environ['GITHUB_REF'].removeprefix('refs/heads/')+'-mac'
    repo='repos/'+os.environ['GITHUB_REPOSITORY']
    def api(path,missing=False):
        for attempt in range(4):
            q=subprocess.run(['gh','api',repo+path],capture_output=True,timeout=60)
            if not q.returncode:return json.loads(q.stdout)
            if missing and b'HTTP 404' in q.stderr:return None
            time.sleep(3)
        raise RuntimeError('receipt transport')
    end=time.monotonic()+7200
    while time.monotonic()<end:
        ref=api('/git/ref/heads/'+branch,True)
        if ref is not None:break
        time.sleep(12)
    else: raise TimeoutError
    rev=ref['object']['sha']
    assert ref['ref']=='refs/heads/'+branch and re.fullmatch('[0-9a-f]{40}',rev)
    commit=api('/commits/'+rev)
    assert [p['sha'] for p in commit['parents']]==[CODE]
    [file]=commit['files']
    assert file['status']=='added' and file['filename']=='M4-MAC-RECEIPT.json'
    obj=api('/git/blobs/'+file['sha'])
    assert obj['encoding']=='base64' and obj['size']<16384
    data=base64.b64decode(obj['content'])
    v=json.loads(data)
    assert data==encode(v)+b'\n' and v['context']==context()
    save(OUT/'received'/'lock-macOS.json',v)
    note('received-lock-macOS',transport=rev,receipt=sha(data))
    return v

def commitment(buf):
    assert len(buf)==64
    return sha(b'core-s/M4/1;seed=32;salt=32;'+buf)

def run(stage):
    keeper=JOB=='keeper'
    assert keeper==(stage in ('commit','merge','reveal'))
    if stage=='commit':
        random=secrets.token_bytes(64)
        with os.fdopen(os.open(SECRET,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(random)
        save(OUT/'commit.json',dict(context=context(),commitment=commitment(random),layout=LAYOUT,
               method='SHA256(core-s/M4/1;seed=32;salt=32; || seed || salt)',source=read(OUT/'source.json')['checked']))
    if stage=='await':
        c=fetch('pledge','commit')
        assert c['layout']==LAYOUT
    if stage=='merge':
        locks={}
        for h,t in TARGETS.items():
            r=apple() if h=='macOS' else fetch('lock-'+h,'receipt')
            assert r['host']==h and r['target']==t and r['pledge']==digest(OUT/'commit.json')
            assert r['build']['binary']==r['pins']['candidate']==r['installed'] and r['build']['revision']==PRODUCT
            assert r['build']['target']==t and r['registry']==5
            assert all(len(r[k])==64 for k in ('archive','sdk','filter','installer','policy','judges','sums'))
            locks[h]=r
        for name in ('sdk','filter','installer','policy','judges'):
            assert len({l[name] for l in locks.values()})==1
        assert len({l['archive'] for l in locks.values()})==len({l['installed'] for l in locks.values()})==3
        save(OUT/'merged.json',dict(context=context(),locks=locks,pledge=digest(OUT/'commit.json')))
    if stage=='reveal':
        m=fetch('trilock','merged')
        assert m==read(OUT/'merged.json')
        buf=SECRET.read_bytes()
        assert commitment(buf)==read(OUT/'commit.json')['commitment']
        marker=TMP/'reveal-once'
        marker.touch(exist_ok=False)
        records=generate(buf[:32])
        assert len(records)==len({v['id'] for v in records})==144
        save(OUT/'manifest.json',dict(context=context(),merged=digest(OUT/'merged.json'),records=records))
        SECRET.unlink()
        note('revealed-in-keeper',count=len(records),shared=digest(OUT/'manifest.json'))
    if stage=='join':
        m=fetch('trilock','merged')
        assert m['locks'][HOST]==read(OUT/'receipt.json') and m['locks'][HOST]['pins']==pins()
        assert m['pledge']==digest(OUT/'received/pledge.json')
        q=fetch('cases','manifest')
        assert q['merged']==digest(OUT/'received/trilock.json') and len(q['records'])==144
        assert not (TMP/'sealed-material').exists()

if __name__=='__main__':
    try:run(sys.argv[1])
    except Exception as e:fail(e)
