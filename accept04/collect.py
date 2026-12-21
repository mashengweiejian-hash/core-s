"""Export only numeric/public fixture results and digests. No process environment or raw build logs."""
from common import *
import re
def run():
    if JOB=='keeper':return
    for mask in ['dist/receipt.json','dist/sharing.jsonl','dist/negative.json','dist/bundle/SHA256SUMS','bench/report/*.json*',
                 'g/actual/*.jsonl','g/released/*.jsonl','*/records/events.jsonl','preview_binding/*/records/events.jsonl',
                 'validate/report/events.jsonl','redirect/events.jsonl','stats_protocol/events.jsonl','default/**/decisions.jsonl','new/**/decisions.jsonl']:
        for p in LAB.glob(mask):
            if not p.is_file() or p.is_symlink():continue
            buf=p.read_bytes()
            rel=p.relative_to(LAB)
            if b'Authorization: ' in buf or b'://x-access-token:' in buf:raise ValueError('credential')
            if p.name=='decisions.jsonl':
                buf=b''.join(encode(dict(id=v['id'],passed=v['passed'],raw=sha(encode(v))))+b'\n'
                             for v in map(json.loads,buf.splitlines()))
            dest=OUT/'regression'/rel
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(buf.replace(str(TMP).encode(),b'$TEMP').replace(str(ROOT).encode(),b'$PRODUCT'))
    save(OUT/'digest-index.json',{f.relative_to(OUT).as_posix():digest(f) for f in OUT.rglob('*') if f.is_file()})
if __name__=='__main__':run()
