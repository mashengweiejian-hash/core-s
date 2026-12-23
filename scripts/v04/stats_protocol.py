"""Black-box M1.1 checks on synthetic Cargo workspaces, separate from the G2 oracle."""
import json
from pathlib import Path
import subprocess
import sys
from validate import Site

STANDARD = {'added','executed','visited','reused','invalidated','read','published'}
VIEW = ('--schema','core.agent.v2')
EXT = ('--preview-stats',)


def clean(obj):
    if isinstance(obj,dict):
        assert not obj.keys() & {'preview_cache','advice','elapsed_ms','prepare_us','copy_us','image_bytes'}
        for value in obj.values():
            clean(value)
    elif isinstance(obj,list):
        for value in obj:
            clean(value)


def check(root, prefix):
    site=Site(root,prefix)
    def call(*args, rc=0, rule='v0.4', stats=True):
        flags=['--stats'] if stats else []
        c=subprocess.run([site.cli,*args,'--json','--rules',rule,*flags],
                         cwd=site.work,env=site.env,capture_output=True,timeout=300)
        assert c.returncode==rc,(args,c.returncode)
        doc=json.loads(c.stdout)
        if rc==3:
            assert doc['status']=='ERROR' and 'preview_cache' not in doc
            return
        assert ('preview_cache' in doc)==('--preview-stats' in args)
        assert ('cache' in doc)==stats
        if stats:
            cache=doc['cache']
            assert STANDARD <= cache.keys() and 'preview_cache' not in cache
            assert ('advice' in cache)==('--schema' in args)
        return doc

    def evidence():
        files=list((site.target/'core/v1').glob('*/state.json'))
        assert len(files)==1
        state=json.loads(files[0].read_bytes())
        clean(state)
        return state

    def inspect():
        before=evidence()
        state=before['payload']
        for command in ('query','impact'):
            doc=call(command,'meter::run')
            clean(doc)
            if command=='impact':
                assert state['change']==doc['result']['last_change']
        assert evidence()==before

    good=site.lib.read_text()
    for arg in [("check",*EXT),("check",*VIEW,*EXT)]:
        call(*arg,rule='v0.3',rc=3)
    call('check',*EXT,rc=3,stats=False)
    call('query','meter::run',*EXT,rc=3)
    call('impact','meter::run',*EXT,rc=3)
    for name,source in [('unbound',good.replace('{value}','{missing(value)}')),
                        ('rename',good.replace('{value}','{gone(value)}')+'fn moved(n:u8)->u8{n}')]:
        if name=='rename':
            site.lib.write_text(source.replace('fn moved','fn gone'))
            assert call('check',*VIEW,*EXT)['preview_cache']==[]
            inspect()
        site.lib.write_text(source)
        for flags in [(),('--cold',),(*VIEW,*EXT),(*EXT,'--cold')]:
            reject=call('check',*flags,rc=1)
            assert reject['status']=='REJECT'
            assert any(e['code']=='E0425' for e in reject['diagnostics'])
            assert set(reject['cache'])==STANDARD|({'advice'} if '--schema' in flags else set())
            assert reject['cache']['reused']=={} and not reject['cache']['published']
            assert reject.get('preview_cache',[])==[]
            if '--cold' not in flags:
                assert evidence()['status']=='revoked'
        site.lib.write_text(good)
        fixed=call('check',*VIEW,*EXT)
        assert fixed['cache']['published'] and not fixed['cache']['reused']
        assert fixed['preview_cache']==[]
        inspect()
        print(name,'reject, revoke, repair and inspect OK',flush=True)
    assert not site.packs.exists()
    for name,n in [('empty',0),('one',1)]:
        site.set(name)
        # The first failure revokes the preceding snapshot. Compare the
        # two views from the same revoked state, including cache.read.
        first=call('check',rc=1)
        assert not first['cache']['published'] and evidence()['status']=='revoked'
        ordinary=call('check',rc=1)
        detail=call('check',*EXT,rc=1)
        assert ordinary['cache']['read']==detail['cache']['read']=='revoked'
        assert len(detail.pop('preview_cache'))==n and detail==ordinary
        assert set(ordinary['cache'])==STANDARD|({'previews'} if n else set())
        assert evidence()['status']=='revoked'
        print(name,'legacy stats and explicit output OK',flush=True)


if __name__=='__main__':
    check(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
