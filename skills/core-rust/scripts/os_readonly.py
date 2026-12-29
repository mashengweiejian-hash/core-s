"""Local v0.8 and selected v1.0 library projection. Only method and symbol are caller-controlled.

The host authenticates an immutable editor/CLI publication or a filtered PR
receipt, independently pins operator policy and supplies the live state twice.
No refresh, tools, source access or output channel.
"""
from hashlib import sha256
import json
import re
import agent

TARGETS = ("aarch64-unknown-none", "x86_64-unknown-none")
GRADES = {"verified":"PROVED (V)", "trusted_boundary":"TRUSTED (T)",
          "violation":"REJECT (F)", "unknown":"UNKNOWN (U)"}
LOSSES = ("VERIFIED_TO_TRUSTED", "VERIFIED_TO_UNKNOWN", "VERIFIED_TO_REJECT")


def encode(x):
    return json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def valid(ok):
    if not ok:
        raise ValueError()


def project(doc, pin, acl, code):
    t, name = pin["target"], pin["symbol"]
    modern = pin["rules"] == "v1.0"
    targets = (*TARGETS, "aarch64-unknown-none-softfloat") if modern else TARGETS
    valid(type(code) is int and code==pin["exit"] and t in targets and acl["target"]==t)
    if modern:
        scope = pin["scope"]
        selected = scope["selected"]
        valid(scope["workspace_complete"] is False and selected["kind"] == ["lib"]
              and type(scope["features"]) is list and type(scope["uncovered"]) is list)
        valid(scope == acl["scope"] == (doc["scope"] if pin["method"] == "diff"
                                        else doc["platform"]["scope"]))
        if pin["method"] == "query":
            valid(scope == doc["coverage"]["scope"] and name.startswith(selected["package"]+"::"))
        acl = {k:v for k,v in acl.items() if k != "scope"}
    valid(set(acl)=={"symbols","boundaries","target"} and type(acl["symbols"]) is list
          and type(acl["boundaries"]) is list)
    valid(all(agent.valid(agent.SYMBOL,s) for s in acl["symbols"]) and
          all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}",s) for s in acl["boundaries"]))
    symbols=set(acl["symbols"]).intersection(pin["symbols"])
    state=pin["state"]
    if pin["method"]=="diff":
        valid(name is None and set(state)=={"base","head"} and
              all(re.fullmatch("[a-f0-9]{40}",s) for s in state.values()))
        valid(doc["target"]==t and doc["rules"]==pin["rules"] and doc["pair"]==state and
              doc["includes_uncommitted"] is False and doc["l2_executed"] is False)
        valid(code in range(3) and doc["verdict"]==("NO_REGRESSION","REGRESSION","INCOMPLETE")[code])
        changes=[]
        for symbol,reason in doc["changes"]:
            valid(reason in LOSSES and code==1)
            if symbol in symbols:
                changes.append([symbol,reason])
        return dict(status=doc["verdict"],changes=changes,includes_uncommitted=False)
    valid(pin["method"]=="query" and name in symbols and type(state["epoch"]) is str and state["epoch"])
    valid(all(type(state[k]) is int and state[k]>0 for k in ("version","generation")))
    valid(doc["schema"]=="core.agent.v3" and doc["command"]=="check" and doc["rules"]==pin["rules"]
          and doc["platform"]["triple"]==t and doc["l2"]["executed"] is False and
          agent.valid(agent.SNAPSHOT,state["snapshot"]) and doc["snapshot"]==state["snapshot"])
    status=doc["status"]
    valid(status==state["status"] and doc["strict_exit_code"]==code and
          {"PASS":0,"CONDITIONAL":2,"REJECT":1,"UNKNOWN":2}[status]==code)
    c=doc["coverage"]
    valid(c["complete"] is True and c["R"]==len(doc["roots"])==sum(c[x] for x in "VTUF"))
    valid(status==("REJECT" if c["F"] else "UNKNOWN" if c["U"] else "CONDITIONAL" if c["T"] else "PASS"))
    if status in ("UNKNOWN","REJECT"):
        return dict(status=status)
    row=doc["roots"][name]
    grade=GRADES[row["evidence"]]
    sites=row["boundaries"]
    valid(grade==row["grade"] and type(sites) is list)
    if sites:
        valid(grade==GRADES["trusted_boundary"] and c["T"]>0)
        allowed=set(acl["boundaries"]).intersection(pin["boundaries"])
        valid(all(b["id"] in allowed and not b["reason"] and b["guard"]["target"]==t for b in sites))
    else:
        valid(grade==GRADES["verified"] and c["V"]>0)
    return dict(status="FOUND",symbol=name,grade=grade,boundaries=sorted({b["id"] for b in sites}))


def read(method, symbol=None, *, published, current, policy, wire, returncode, rules):
    def empty(why):
        result = dict(schema="core.readonly.v1", status=why)
        if rules in ("v0.8", "v1.0"):
            result["rules"] = rules
        return result

    def fence():
        live=current()
        if not live:
            return empty("STALE")
        if live["connected"] is not True or live["trusted"] is not True:
            return empty("DENIED")
        if live["state"].get("status")=="DRAFT":
            return empty("DRAFT")
        if encode(live)!=stamp:
            return empty("STALE")
        return None

    try:
        stamp=encode(published)
        blocked=fence()
        if blocked:
            return blocked
        pin=agent.decode(stamp)
        valid(pin["method"]==method and pin["symbol"]==symbol and pin["rules"]==rules and rules in ("v0.8","v1.0"))
        valid(type(pin["policy_epoch"]) is int and pin["policy_epoch"]>=0)
        for data,key in ((policy,"policy_sha256"),(wire,"receipt_sha256")):
            valid(type(data) is bytes and sha256(data).hexdigest()==pin[key])
        view=project(agent.decode(wire),pin,agent.decode(policy),returncode)
        return fence() or dict(schema="core.readonly.v1",rules=rules,target=pin["target"],
                               scope="permitted_subset",**view)
    except (AttributeError,KeyError,TypeError,ValueError,IndexError,RuntimeError,OSError,StopIteration):
        return empty("DENIED")
