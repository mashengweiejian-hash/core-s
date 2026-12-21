"""Independent stratification and truth. Only called once in the keeper after merged lock."""
import random
LAYOUT={
 'native':['owner','busy','mtime','pending'],
 'reuse':['manifest','identity','lease','escape'],
 'install':['target','digest','traversal','busy'],
 'dynamic':['repeat-add','repeat-sub','rewrite-left','rewrite-right','parent','callee','branch-x','branch-d','signed','wrap','outside-budget','outside-index'],
 'mixed':['foreign','external-add','alias','shadow','derive','dto','drop','coercion','feature-call','feature-new','outside-call','outside-expansion'],
 'boundary':['identity','replace','direct','transitive','fork','multi','precondition','effects','ffi-bytes','ffi-grant','outside-library','outside-write'],
 'behavior':['atomic-a','atomic-b','relation-a','relation-b','count-a','count-b','order-a','order-b','step-a','step-b','outside-rule','outside-type'],
 'candidate':['consume-a','consume-b','alloc-ref','alloc-inv','panic-ref','panic-inv'],
 'privacy':['private-path','hidden-order','private-trust','warning'],
 'advisory':['term','syntax','root','safety'],
 'version':['schema','mode']}
def truth(f,i,fault):
    if i>=10:return 'UNKNOWN'
    if f in ('native','reuse','install'):
        return (dict(native=['owner-refused','protected','stale','interrupted'],
            reuse=['unavailable','built','unavailable','unavailable'],install=['refused']*4)[f][i]
            if fault else {'native':'PASS','reuse':'hit','install':'installed'}[f])
    if f=='dynamic':return 'PANIC' if fault else 'PASS'
    if f=='mixed':return ('violation' if i in (1,3,5,9) else 'unknown') if fault else 'verified'
    if f=='boundary':return ('violation' if i in (2,3) else 'unknown') if fault else 'trusted_boundary'
    if f=='behavior':return 'COUNTEREXAMPLE' if fault else 'BOUNDED_PASS'
    if f=='candidate':return 'empty' if fault else 'exact'
    if f=='privacy':return 'same'
    if f=='advisory':return (1 if i==3 else 2) if fault else 0
    return 'blocked' if fault else 'negotiated'

def generate(seed):
    rng=random.Random(seed)
    data=[]
    for f,group in LAYOUT.items():
        for i,name in enumerate(group):
            # No host or product feedback. Both sides share every parameter but one.
            p=dict(tag='x'+rng.randbytes(7).hex(),n=rng.randrange(5,16),
                   count=rng.randrange(31,60),limit=rng.randrange(3,8))
            for side in ([1] if i>=10 else [0,1]):
                data.append(dict(id=f+'.'+name+'.'+str(side),family=f,i=i,variant=name,
                                 fault=bool(side),parameters=p,want=truth(f,i,side)))
    return data
