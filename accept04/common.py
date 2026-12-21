from pathlib import Path
import hashlib, json, os, sys, subprocess, shutil, time, platform, traceback
ROOT=Path.cwd().resolve()
HERE=Path(__file__).resolve().parent
HOST=os.environ['RUNNER_OS']
JOB=os.environ['M4_ROLE']
RUN=os.environ['GITHUB_RUN_ID']
TMP=Path(os.environ['RUNNER_TEMP']).resolve()
LAB=Path(os.environ['M4_LAB'])
OUT=TMP/'evidence'
BIN='cargo-core'+('.exe' if os.name=='nt' else '')
NEW=TMP/'core-install/bin'/BIN
BASE=LAB/'r/bin'/BIN
PRODUCT='6dd99b9fbe7bb56e63f14ad310e79f55ed46533f'
TREE='8f2b35f07440ad5a84938bc7c2f32ee6b22c619d'
RELEASE='867d4cb140593c4f7122aabd991883feb4cae2ae'
TARGETS={'Linux':'x86_64-unknown-linux-gnu','Windows':'x86_64-pc-windows-msvc','macOS':'aarch64-apple-darwin'}
CODE=os.environ['GITHUB_SHA']
sys.path[:0]=[str(ROOT/p) for p in ('scripts/v04/m3','scripts/v04/mixed','scripts/v04','scripts')]
def sha(b):return hashlib.sha256(b).hexdigest()
def digest(p):return sha(Path(p).read_bytes())
def encode(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()
def read(p):return json.loads(p.read_bytes())
def save(p,v):
    p.parent.mkdir(exist_ok=True,parents=True)
    with p.open('xb') as f:f.write(encode(v)+b'\n')
def note(k,**kw):
    with (OUT/'log.jsonl').open('ab') as f:f.write(encode(dict(event=k,utc=time.time(),**kw))+b'\n')
    print(k,flush=True)
def fail(err):
    t=[(Path(f.filename).name,f.lineno,f.name) for f in traceback.extract_tb(err.__traceback__)]
    note('HOLD',kind=type(err).__name__,frames=t)
    print(type(err).__name__,t,flush=True)
    sys.exit(1)
def context():
    d=read(OUT/'source.json')
    return dict(run=RUN,controller=CODE,product=PRODUCT,tree=TREE,baseline=RELEASE,controls=sha(encode(d['checked'])))
def pins():
    return dict(candidate=digest(NEW),baseline=digest(BASE))
