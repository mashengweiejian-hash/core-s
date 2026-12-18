"""Rust template expander. No execution, checking or expected-output lookup."""
import hashlib

SAFE = "#[core_contracts::contract(no_alloc,no_panic)]\n"
TERM = "#[core_contracts::contract(no_alloc,no_panic,must_consume(permit))]\n"


def parameters(seed, gate, family, variant, outside):
    def word(key):
        text = "%s/%s/%d/%d/%s" % (gate, family, variant, outside, key)
        return hashlib.sha256(seed+text.encode()).hexdigest()
    def name(key):
        return key+"_"+word(key)[:9]
    p = {k:name(k) for k in ("lib", "run", "probe", "op", "arg", "folder", "raw", "alias", "token")}
    p.update(k=2+int(word("width")[:4],16)%6, byte=2+int(word("marker")[:4],16)%121,
             ty="Seal"+word("owner")[:9], state="Life"+word("enum")[:9],
             provider="park_"+word("provider")[:9], other="mill_"+word("other")[:9],
             slot=int(word("direction")[-1],16)%2)
    return p


def resource(p):
    return ("pub enum "+p["state"]+" {Open,Closed}\n"
            "#[core_contracts::contract(resource(state=phase,initial=Open,terminal(Closed)))]\n"
            "pub struct "+p["ty"]+" {phase:"+p["state"]+"}\n")


def suffix(p, name="permit"):
    return name+".phase="+p["state"]+"::Closed;"


def project(p, src, meta="", deps=None):
    return dict(lib=p["lib"], folder=p["folder"], source=src, meta=meta, deps=deps or {})


def imports(p, i, arm):
    a,b = ("upstream","rival") if not p["slot"] else ("rival","upstream")
    key,alias=p["probe"],p["alias"]
    def provider(broken):
        stmt="let _z=Box::new("+str(p["byte"])+"u8);" if broken else ""
        return ("pub mod bay {pub mod deck {"+SAFE+"pub fn "+key+"(){"+stmt+"}"+
                SAFE+"pub fn beacon(){}}}")
    deps={a:[p["provider"],provider(arm=="fault")], b:[p["other"],provider(False)]}
    start=a+"::bay::"
    imports=[
        start+"{deck::{"+key+" as "+alias+",beacon}}",
        start+"{self as harbor,deck::{self,"+key+" as "+alias+"}}",
        "::"+start+"{deck::{beacon,"+key+" as "+alias+"}}",
        start+"deck::{self as route,"+key+" as "+alias+"}",
    ]
    extra=["beacon();","deck::beacon();harbor::deck::beacon();","beacon();","route::beacon();"][i]
    ins="use "+imports[i]+";"
    if arm=="outside":
        ins=["use "+start+"deck::{"+key+" as "+alias+",*};",
             "pub use "+start+"deck::{"+key+" as "+alias+"};"][i]
        extra=""
    return project(p,ins+"\n"+SAFE+"pub fn "+p["run"]+"(){"+extra+alias+"()}",deps=deps)


def semantic(p,f,i,arm):
    bad=arm=="fault"
    beyond=arm=="outside"
    k,b=p["k"],p["byte"]
    fn=SAFE+"pub fn "+p["run"]
    take=resource(p)+TERM+"pub fn "+p["run"]+"(mut permit:"+p["ty"]+","
    pay=suffix(p)
    act="" if bad else pay
    if f=="group":
        return imports(p,i,arm)
    if f=="match":
        if beyond:
            pat=["Some(ref mut piece)", "Some(piece @ 0..=5)"][i]
            s=fn+"(mut src:Option<u8>){match src{"+pat+"=>{},_=>{}}}"
        elif i<2:
            exit_code=act if not i else act+"return;"
            s=(take+"op:Result<u8,u8>){match op {Result::Ok(v)|core::result::Result::Err(v) if v >= "+
               str(b)+"=>{"+pay+"},Ok(_)|Err(_)=>{"+exit_code+"}}}")
        elif i==2:
            s=(take+"src:Option<u8>){match src{Option::Some(v) if v<"+str(b)+"=>{"+pay+
               "},Option::None|Option::Some(_)=>{"+act+"}}}")
        else:
            block="let n=next?;"+pay+"Some(n)" if bad else pay+"let n=next?;Some(n)"
            s=(take+"src:Result<u8,u8>,next:Option<u8>)->Option<u8>{match src {Result::Ok(_)=>{"+
               block+"},Result::Err(_)=>{"+pay+"None}}}")
    if f=="write":
        decl="pub struct Pod{count:u8,side:u8} pub struct Rack{pod:Pod,spare:u8}\n"
        head=fn+"(h:&mut Rack){"
        field="count" if bad else "side"
        if beyond:
            if i==0:
                s=decl+head+"let ptr=&mut h.pod.count;*ptr+="+str(k)+";}"
            else:
                s=decl+"fn pick(h:&mut Rack)->&mut Pod{&mut h.pod}"+head+"pick(h).count+=1;}"
        else:
            helper=""
            write="h.pod."+field+"=255;"
            if i==1:
                write="h.pod=Pod{count:"+("255" if bad else "0")+",side:255};"
            if i in (2,3):
                ty,path,obj=[("Rack","v.pod.","h"),("Pod","v.","&mut h.pod")][i-2]
                helper="fn patch(v:&mut "+ty+"){"+path+field+"=255;}"
                write="patch("+obj+");"
            s=decl+helper+head+"if h.pod.count<="+str(255-k)+"{"+write+"h.pod.count+="+str(k)+";}}"
    if f=="arithmetic":
        ty="i8" if i==2 else "u8"
        if beyond:
            body=["let _=left.checked_add(delta);","if left<"+str(k)+" && delta<"+str(k)+"{"+
                  "let _=left+delta;"*(26+k)+"}"][i]
        else:
            cond=["delta>0 && left<=u8::MAX-delta"+("+1" if bad else ""),
                  "delta>0 && left"+("<" if bad else ">=")+"delta",
                  "delta<0"+("" if bad else " && left>=i8::MIN-delta"),
                  "left.checked_add(delta).is_"+("none" if bad else "some")+"()"][i]
            op="-" if i==1 else "+"
            body="if "+cond+"{let _out=left"+op+"delta;}"
        s=fn+"(left:"+ty+",delta:"+ty+"){"+body+"}"
    if f=="error":
        if beyond:
            if i==0:
                s=("pub enum Issue{Low} impl From<u8> for Issue {fn from(_:u8)->Self{Issue::Low}}"+
                   fn+"(x:Option<u8>)->Result<u8,Issue>{Ok(x.ok_or("+str(b)+"u8)?)}")
            else:
                s=fn+"(x:Option<u8>)->Result<u8,i64>{Ok(x.ok_or("+str(b)+")?)}"
        else:
            typ=["u8","u16","i16","u16"][i]
            helper="fn read(x:Option<u8>)->Result<u8,u8>{Ok(x.ok_or("+str(b)+"u8)?)}" if i==3 else ""
            attempt="read(x)?;" if i==3 else "x.ok_or("+str(b)+"u8)?;"
            s=helper+take+"x:Option<u8>)->Result<(), "+typ+">{"+(
                attempt+pay if bad else pay+attempt)+"Ok(())}"
    if f=="window":
        if beyond:
            s=[fn+"(x:&[u8],width:usize)->bool{x.windows(width).any(|r| r[0]=="+str(b)+")}",
               fn+"(x:&[u8]){let mut seen=false;let _=x.windows("+str(k)+").any(|r|{seen=true;false});}"][i]
        else:
            width=0 if bad and i==3 else k
            n=k if bad and i!=3 else k-1
            test="part["+str(n)+"]=="+str(b)
            if i==1: test="part[0]=="+str(b)+" && "+test
            if i==2: test="part.len()=="+str(k)+" && "+test
            s=fn+"(x:&[u8])->bool{x.windows("+str(width)+").any(|part|"+test+")}"
    if f=="fold":
        if beyond:
            s=[fn+"(x:&[i64])->Option<i64>{x.iter().rev().try_fold(0i64,|a,&n|a.checked_add(n))}",
               fn+"(x:&[i64])->Option<(i64,i64)>{x.iter().try_fold((0i64,1i64),|(a,c),&n|Some((a,n)))}"][i]
        else:
            op="-" if i==1 else "+"
            trans="acc.checked_"+("sub" if i==1 else "add")+"(item)"
            if bad and i!=3:trans="Some(acc"+op+"item)"
            if i==2:trans=trans.replace("item","*item")
            fold="data.iter().try_fold(0i64,|acc,"+("" if i==2 else "&")+"item|"+trans+")"
            if i==3:
                step="let value="+fold+"?;"
                s=take+"data:&[i64])->Option<i64>{"+(step+pay if bad else pay+step)+"Some(value)}"
            else:
                s=fn+"(data:&[i64])->Option<i64>{"+fold+"}"
    return project(p,s)


def operation(p,f,i,arm,alternate=False):
    op,arg,entry,lib=p["op"],p["arg"],p["run"],p["lib"]
    raw=("hidden_b_" if alternate else "hidden_a")+p["raw"]
    empty=arm=="empty"
    rules=dict(symbols=[lib+"::"+entry,lib+"::"+op],paths=["crate::"+op],
               bindings=[arg],terminals=["Closed"],numeric_actions=False)
    meta=""
    if f=="MUST_EXIT":
        pre=resource(p)
        end=suffix(p)
        decl=TERM+"pub fn "+op+"(mut permit:"+p["ty"]+"){"+end+"}"
        if empty:
            if i==0:decl="mod inside{use super::{"+p["ty"]+","+p["state"]+"};"+decl+"}"
            if i==1:rules["paths"]=[]
            if i==2:decl=decl.replace("){",",_channel:u32){")
            if i==3:decl=decl.replace(TERM,"")
        src=pre+decl+"\n"+SAFE+"pub fn "+entry+"("+arg+":"+p["ty"]+"){}"
    else:
        panic=f=="PANIC"
        amount=str(p["byte"])
        old="fn "+raw+"(v:u8)->u8{"+("v+"+amount if panic else "let _mem=Box::new(v);v")+"}"
        call=raw+"("+arg+")"
        condition=""
        if panic:
            api="v.checked_add("+amount+")"
            if empty and i==0:api="Some(v.wrapping_add("+amount+"))"
            if empty and i==1:api="Some(v.checked_add("+amount+").unwrap_or(0))"
            new=SAFE+"pub fn "+op+"(v:u8)->Option<u8>{"+api+"}"
            body="->Option<u8>{Some("+call+")}"
            if empty and i==2:body="->u8{"+call+"}"
        else:
            new=SAFE+"pub fn "+op+"(v:u8)->u8{v}"
            if i==2 and not empty:condition="if "+arg+"==0{return "+arg+";}"
            body="->u8{"+condition+call+("+1" if i==3 and empty else "")+"}"
        from_id=lib+"::"+raw
        if not panic and empty and i==0:from_id=lib+"::not_selected"
        to_id=lib+"::"+op
        if not panic and empty and i==1:to_id=p["other"]+"::"+op
        propagate=panic and not (empty and i==3)
        meta=('[[workspace.metadata.core.replacements]]\nfrom="'+from_id+'"\nto="'+to_id+
              '"\npropagate='+str(propagate).lower()+'\n')
        if not panic and i==2:meta+="nonzero=[0]\n"
        src=old+"\n"+new+"\n"+SAFE+"pub fn "+entry+"("+arg+":u8)"+body
    src+="\nfn "+raw+"_warn()->u8{"+str(2 if alternate else 3)+"}\n"
    return project(p,src,meta),rules
