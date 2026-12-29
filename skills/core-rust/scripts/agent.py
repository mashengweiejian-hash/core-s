#!/usr/bin/env python3
"""Trusted local broker. No uploads. Only reconstruct a small public JSON view."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMMANDS = {"check", "query", "impact", "verify", "replay"}
STATUS = {"PASS", "REJECT", "UNKNOWN", "STALE", "AMBIGUOUS", "NOT_FOUND",
          "BOUNDED_PASS", "COUNTEREXAMPLE", "ERROR", "NOT_RUN"}
CODES = {"MUST_EXIT", "MUST_REPEAT", "PANIC", "ALLOC", "UNKNOWN", "STALE"}
REASONS = {"NON_CONSTANT_OFFSET", "ERROR_CONVERSION", "UNSUPPORTED_SLICE",
           "UNSUPPORTED_EXPRESSION", "MISSING_CONTRACT", "L1_REQUIRED",
           "ADAPTER_BUILD_FAILED", "UNPAID_AT_DROP", "STALE", "NO_ADAPTER",
           "UNBOUND_ADAPTER", "REPLAY_BINDING_CHANGED", "UNSUPPORTED_IMPORT"}
NAME = r"[A-Za-z_][A-Za-z0-9_]*"
SYMBOL = NAME + "(?:::" + NAME + ")+"
SNAPSHOT = r"s_[0-9a-f]{64}"
CE = r"ce_[0-9a-f]{64}"


def valid(fmt, value):
    return isinstance(value, str) and re.fullmatch(fmt, value)


def require(ok):
    if not ok:
        raise ValueError("invalid input")


def policy(path,v3=False):
    # This file belongs to the local operator. Never learn names from diagnostics.
    data = decode(Path(path).read_bytes())
    if v3:
        grants=data.pop('preview_evidence',{})
        require(type(grants) is dict)
        for name, grant in grants.items():
            require(name in data['symbols'] and set(grant)=={'domain','clauses'})
            require(type(grant['clauses']) is list and all(type(c) is str for c in grant['clauses']))
            require(type(grant['domain']) is dict)
        ids=data.pop('boundaries')
        require(type(ids) is list and all(valid(r'[A-Za-z][A-Za-z0-9_.-]{0,95}',s) for s in ids))
    require(set(data) == {"symbols", "bindings", "paths", "terminals", "numeric_actions"})
    for key, pattern in (("symbols", SYMBOL), ("bindings", NAME),
                         ("paths", r"(?:::)?"+SYMBOL), ("terminals", NAME)):
        require(type(data[key]) is list and all(valid(pattern, v) for v in data[key]))
        data[key] = set(data[key])
    require(type(data["numeric_actions"]) is bool)
    if v3: data.update(boundaries=set(ids), preview_evidence=grants)
    return data


def operations(diag, rules):
    rows = []
    for op in diag.get("available_operations", []):
        if op.get("symbol") not in rules["symbols"] or op.get("call_path") not in rules["paths"]:
            continue
        args, consumed, effects = op["arguments"], op["consumes"], op["establishes"]
        if any(type(a) is not list for a in (args, consumed, effects)):
            continue
        if not set(args+consumed) <= rules["bindings"]:
            continue
        if not effects or any(e.get("resource") not in consumed or
                              e.get("terminal") not in rules["terminals"] for e in effects):
            continue
        rows.append(dict(symbol=op["symbol"], call_path=op["call_path"],
                         arguments=args, consumes=consumed,
                         establishes=[dict(resource=e["resource"], terminal=e["terminal"]) for e in effects]))
    return rows


def diagnostic(d, rules):
    if d.get("severity") == "warning":
        return None
    if d.get("source") == "rustc":
        return {"code": "RUSTC"}
    item = {"code": d["code"] if d.get("code") in CODES else "OTHER"}
    if d.get("reason") in REASONS:
        item["reason"] = d["reason"]
    if d.get("symbol") in rules["symbols"]:
        item["symbol"] = d["symbol"]
        if item["code"] == "MUST_EXIT":
            item["available_operations"] = operations(d, rules)
            item["operation_scope"] = "permitted_subset"
    return item


def l2_view(raw, rules):
    require(raw.get("status") in STATUS)
    info = {"status": raw["status"]}
    if raw.get("reason") in REASONS:
        info["reason"] = raw["reason"]
    if raw.get("symbol") not in rules["symbols"]:
        return info
    info["symbol"] = raw["symbol"]
    if valid(CE, raw.get("ce_id")):
        info["ce_id"] = raw["ce_id"]
    if type(raw.get("reproduced")) is bool:
        info["reproduced"] = raw["reproduced"]
    if type(raw.get("attempts")) is int:
        info["attempts"] = raw["attempts"]
    record = raw.get("counterexample")
    if record and rules["numeric_actions"]:
        # Optional, only for domains whose unsigned test arguments are public.
        public = []
        domain = record["domain"]["ops"]
        for step in record["minimal"]["sequence"]:
            i, args = step["op"], step["args"]
            require(type(i) is int and 0 <= i < len(domain))
            symbol = domain[i]["symbol"]
            if symbol not in rules["symbols"]:
                return info
            require(type(args) is list and all(type(x) is int and 0 <= x < 2**64 for x in args))
            public.append({"symbol": symbol, "args": args})
        info["sequence"] = public
    return info


EFFECTS = {"no_alloc", "no_panic", "must_consume"}


def canonical(rows):
    # Filter first. Neither multiplicity nor internal traversal order is public.
    return [json.loads(v) for v in sorted({json.dumps(x, sort_keys=True) for x in rows})]


def preview_proof(op, root, rules):
    # Never copy adapter-controlled strings, arguments, counts or ordering.
    v = op["verification"]
    keys = "mode reference_checked scope clause_hits domain bounds seed attempts"
    require(set(v) == set(keys.split()) and v["scope"] == "generated_sequences")
    require(v["mode"] in ("reference", "invariant"))
    inv = v["mode"] == "invariant"
    require(v["reference_checked"] is (not inv))
    hits, domain = v["clause_hits"], v["domain"]
    require(type(hits) is dict and hits and all(type(n) is int and n > 0 for n in hits.values()))
    require(set(domain) == ({"protocol", "ops", "invariant"} if inv else {"protocol","ops"}))
    require(type(domain["protocol"]) is int and domain["protocol"] == (2 if inv else 1))
    if inv:
        require(set(domain["invariant"]) == {"reset", "rules"})
    require(type(domain["ops"]) is list and all(set(a)=={"symbol","args"} for a in domain["ops"]))
    require(root in {a["symbol"] for a in domain["ops"]})
    require(type(v["attempts"]) is int and v["attempts"] > 0 and type(v["seed"]) is int)
    require(set(v["bounds"]) == set("alphabet_size exhaustive_depth order random random_length shrink_limit".split()))
    row = dict(mode=v["mode"], reference_checked=not inv, scope=v["scope"], protocol=domain["protocol"])
    grant = rules.get("preview_evidence", {}).get(root)
    if grant and rules["numeric_actions"] and all(a["symbol"] in rules["symbols"] for a in domain["ops"]):
        # Match the entire explicitly approved domain, including reset and extra rules.
        if json.dumps(domain,sort_keys=True)==json.dumps(grant["domain"],sort_keys=True):
            row.update(domain=grant["domain"],hit_clauses=sorted(set(grant["clauses"]) & hits.keys()))
    return row


def suggestions(d, rules, v3=False):
    kind = "insert" if d["code"] == "MUST_EXIT" else "replace"
    required = {"MUST_EXIT": "must_consume", "ALLOC": "no_alloc", "PANIC": "no_panic"}[d["code"]]
    for op in d["available_operations"]:
        if (op.get("symbol") not in rules["symbols"] or op.get("call_path") not in rules["paths"]
                or op.get("kind") != kind or op.get("behavior") not in ("UNVERIFIED", "BOUNDED_PASS")):
            continue
        args, effects = op.get("arguments"), op.get("guarantees")
        if (type(args) is not list or not set(args) <= rules["bindings"] or type(effects) is not list
                or required not in effects or not set(effects) <= EFFECTS):
            continue
        if kind == "insert":
            safe = operations({"available_operations": [op]}, rules)
            if not safe:
                continue
            row = safe[0]
        else:
            if type(op.get("propagate")) is not bool:
                continue
            row = dict(symbol=op["symbol"], call_path=op["call_path"], arguments=args,
                       propagate=op["propagate"])
            if "nonzero" in op:
                bounds = op["nonzero"]
                if type(bounds) is not list or not all(type(i) is int and 0 <= i < len(args) for i in bounds):
                    continue
                row["nonzero"] = sorted(set(bounds))
        row.update(kind=kind, guarantees=sorted(set(effects)), behavior=op["behavior"])
        if v3 and op["behavior"]=="BOUNDED_PASS":
            row["verification"]=preview_proof(op,d["symbol"],rules)
        yield row


def public_v2(j, rules):
    require(j["command"] == "check" and j["status"] in STATUS)
    errors = []
    for d in j["diagnostics"]:
        if d["severity"] == "warning":
            continue
        if d["source"] == "rustc":
            errors.append({"code": "RUSTC"})
            continue
        if d.get("public_root") is not True or d.get("symbol") not in rules["symbols"]:
            continue
        item = {"symbol": d["symbol"], "code": d["code"] if d["code"] in CODES else "OTHER"}
        if item["code"] in ("MUST_EXIT", "PANIC", "ALLOC"):
            state = d.get("operations_status")
            require(state in ("complete", "incomplete", "disabled"))
            item.update(operation_scope="permitted_subset", operations_status=state,
                        available_operations=canonical(suggestions(d, rules))
                        if d.get("public_site") is True and state == "complete" else [])
        errors.append(item)
    out = dict(schema="core.public.v2", command="check", status=j["status"],
               diagnostics=canonical(errors))
    if valid(SNAPSHOT, j.get("snapshot")):
        out["snapshot"] = j["snapshot"]
    return out


def project(j, rules):
    if j["schema"] == "core.agent.v2":
        return public_v2(j, rules)
    require(j["schema"] == "core.agent.v1" and j["command"] in COMMANDS and j["status"] in STATUS)
    out = dict(schema="core.public.v1", command=j["command"], status=j["status"])
    if valid(SNAPSHOT, j.get("snapshot")):
        out["snapshot"] = j["snapshot"]
    out["diagnostics"] = [v for d in j["diagnostics"] if (v := diagnostic(d, rules))]
    if j.get("result") is not None:
        r = j["result"]
        require(r["id"] in rules["symbols"])
        public = {"id": r["id"]}
        if j["command"] == "query":
            require(r["visibility"] == "pub")
            public["verified"] = r.get("evidence") == "verified"
            for k in ("no_alloc", "no_panic"):
                public[k] = r["declared"].get(k) is True
            public["l2_declared"] = bool(r["declared"].get("pending_l2"))
            fields = ("calls",)
        else:
            fields = ("direct", "indirect", "dependencies", "interface_change_candidates",
                      "body_change_recheck", "interface_revalidation")
        for k in fields:
            require(type(r[k]) is list)
            public[k] = [x for x in r[k] if x in rules["symbols"]]
        public["scope"] = "public_projection_only"
        out["result"] = public
    if j.get("l2"):
        out["l2"] = l2_view(j["l2"], rules)
    return out


def fields(row, names):
    require(type(row) is dict and set(row) <= set(names.split()))


def check_waivers(j, roots, reasons):
    if not j['waived']:
        return
    actual={}
    for name,row in roots.items():
        if row['evidence']=='verified':
            continue
        if row['evidence']=='trusted_boundary':
            require(all(b['reason'] is None for b in row['boundaries']))
            actual[name]='approved_condition'
        else:
            require(row['evidence']=='unknown' and row.get('reviewable')=='literal_shift'
                    and not row['boundaries'] and not row['unresolved'])
            actual[name]='literal_shift'
    require(actual==reasons)
    for issue in j['diagnostics']:
        require(issue['severity']=='warning' or
                (issue['severity']=='unknown' and issue['reason']=='UNMODELED_ARITHMETIC'
                 and actual.get(issue['symbol'])=='literal_shift'))


def public_v3(j, rules, rc):
    fields(j, 'schema command status workspace_status strict_exit_code effective_exit_code waived waiver_reasons '
              'diagnostics roots coverage inventory pending_l2 snapshot result index_available l1 l2 suggestions')
    cmd, state = j['command'], j['status']
    strict, effective = j['strict_exit_code'], j['effective_exit_code']
    expected = {'PASS':0,'CONDITIONAL':2,'UNKNOWN':2,'NOT_RUN':2,'STALE':2,'NOT_FOUND':2,'AMBIGUOUS':2,
                'REJECT':1,'COUNTEREXAMPLE':1,'BOUNDED_PASS':0,'FOUND':0,'ERROR':3}
    require(j['schema']=='core.agent.v3' and cmd in COMMANDS and state in expected)
    require(type(strict) is int and type(effective) is int and type(rc) is int and
            expected[state]==strict and effective==rc and type(j['waived']) is bool)
    reasons=j['waiver_reasons']
    require(type(reasons) is dict and set(reasons.values()) <= {'literal_shift','approved_condition'})
    if j['waived']:
        require(cmd=='check' and state in ('UNKNOWN','CONDITIONAL') and rc==0 and reasons)
    else:
        require(strict==rc and not reasons)
    workspace=j['workspace_status']
    require(workspace in ('PASS','CONDITIONAL','UNKNOWN','STALE','REJECT','ERROR'))
    require(('result' in j)==(state=='FOUND'))
    require(('l2' in j)==('l1' in j)==(cmd in ('verify','replay')))
    require(('suggestions' in j)==(cmd=='check'))
    if cmd=='check':
        require(state==workspace)
        fields(j['suggestions'],'status')
        require(j['suggestions']['status'] in {'complete','incomplete','disabled','unavailable'})
    elif cmd in ('query','impact'):
        require(state in ('FOUND','UNKNOWN','NOT_FOUND','AMBIGUOUS','STALE','REJECT','ERROR'))
    else:
        require(state in ('NOT_RUN','UNKNOWN','REJECT','BOUNDED_PASS','COUNTEREXAMPLE','ERROR','STALE'))
    cov=j['coverage']
    fields(cov,'complete R N V T F U support skipped generated V_over_R V_over_N')
    roots=j.get('roots',{})
    if cov['complete'] is True:
        fields(j['inventory'],'coverage support generated skipped')
        require(all(type(cov[k]) is int and cov[k]>=0 for k in ('R','N','V','T','U','F','support','skipped')))
        require(cov['N']==cov['R']+cov['support']+cov['skipped'])
        require(cov['R']==len(roots)==sum(cov[k] for k in 'VTUF'))
        require(workspace!='PASS' or cov['V']==cov['R']>0)
    else:
        require(cov['complete'] is False and not roots and rc!=0)
    public={}
    counts=dict(verified=0,trusted_boundary=0,unknown=0,violation=0)
    for name,r in sorted(roots.items()):
        fields(r,'boundaries calls contexts declared evidence exits footprint id inferred interface opaque relay '
                 'signature span unresolved visibility entry reviewable grade reasons')
        fields(r['declared'],'no_alloc no_panic must_consume pending_l2')
        require(name==r['id'] and r['evidence'] in counts)
        require(r['grade'] == {'verified':'PROVED (V)', 'violation':'REJECT (F)',
                               'unknown':'UNKNOWN (U)', 'trusted_boundary':'TRUSTED (T)'}[r['evidence']])
        require(type(r['reasons']) is list)
        for detail in r['reasons']:
            fields(detail,'code reason path')
        ids=set()
        for b in r['boundaries']:
            fields(b,'id digest version reason requires sites')
            for site in b['sites']:
                fields(site,'path callers span reason')
            ids.add(b['id'])
        ev=r['evidence']
        require(ev!='verified' or not ids and not r['unresolved'])
        require(ev!='trusted_boundary' or ids and not r['unresolved'])
        counts[ev]+=1
        if name not in rules['symbols'] or r['visibility']!='pub':
            continue
        allowed=ids & rules['boundaries']
        public[name]=dict(evidence=ev,boundaries=sorted(allowed),restricted=ids!=allowed,
                          waiver=reasons.get(name))
    if cov['complete']:
        require(list(counts.values())==[cov[k] for k in 'VTUF'])
        if workspace=='CONDITIONAL':
            require(cov['T']>0 and cov['F']==cov['U']==0)
    check_waivers(j,roots,reasons)
    out=dict(schema='core.public.v3',command=cmd,status=state,workspace_status=workspace,
             strict_exit_code=strict,effective_exit_code=rc,waived=j['waived'],roots=public,
             scope='permitted_subset',R=len(public),V=sum(v['evidence']=='verified' for v in public.values()))
    issues=[]
    for d in j['diagnostics']:
        fields(d,'severity source code reason evidence symbol level span path secondary message public_root '
                 'public_site site edit_policy operations_status operations_error available_operations resource')
        require(d['severity'] in ('warning','unknown','error'))
        if d['severity']=='warning' or d.get('symbol') not in public or not d.get('public_root'):
            continue
        code=d['code']
        item={'symbol':d['symbol'],'code':code if code in CODES else 'OTHER'}
        if code in ('PANIC','ALLOC','MUST_EXIT') and cmd=='check':
            require(d['operations_status'] in ('complete','incomplete','disabled'))
            if 'operations_error' in d:
                require(d['operations_status']=='incomplete' and not d['available_operations'])
                require(d['operations_error'] in {'ADAPTER_MODE','ADAPTER_TRUNCATED','UNBOUND_ADAPTER','L2_INCOMPLETE'})
            for op in d['available_operations']:
                fields(op,'symbol kind behavior arguments call_path guarantees nonzero consumes establishes propagate verification')
                require(op["behavior"] in ("UNVERIFIED","BOUNDED_PASS"))
                require(("verification" in op)==(op["behavior"]=="BOUNDED_PASS"))
            item.update(available_operations=canonical(suggestions(d,rules,True))
                        if d.get('public_site') is True and d['operations_status']=='complete' else [])
        issues.append(item)
    out['diagnostics']=canonical(issues)
    if state=='FOUND':
        r=j['result']
        if cmd=='query':
            require(r['id'] in public and r==roots[r['id']])
            out['result']=dict(id=r['id'],**public[r['id']])
        else:
            fields(r,'id dependent_roots direct recheck roots')
            require(r['id'] in rules['symbols'] or r['id'] in {'boundary:'+x for x in rules['boundaries']})
            out['result']=dict(id=r['id'],dependent_roots=sorted(set(r['dependent_roots']) & public.keys()))
    if cmd in ('verify','replay'):
        z=j['l2']
        fields(j['l1'],'snapshot status')
        fields(z,'status mode reason entry attempts evidence counterexample seed snapshot observed_exits symbol scope '
                 'ce_id reference_checked ids clause_hits domain bounds command origin_snapshot original_root sequence '
                 'trace failure reproduced different_failure executed')
        require(z['status']==state or z['status']=='NOT_RUN' and state==workspace and rc!=0)
        if z['status'] in ('BOUNDED_PASS','COUNTEREXAMPLE'):
            require(workspace in ('PASS','CONDITIONAL') and public[z['symbol']]['evidence']=='verified')
            require(z.get('mode','reference') in ('reference','invariant'))
            if z.get('mode')=='invariant':
                require(z['reference_checked'] is False and z['ids'])
            else:
                require('reference_checked' not in z and 'ids' not in z)
        out['l2']={'status':z['status'],'mode':z.get('mode','reference') if 'symbol' in z else None}
    return out


def unique_object(pairs):
    # json has already decoded Unicode escapes, even inside ignored subtrees.
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def decode(wire):
    return json.loads(wire, object_pairs_hook=unique_object,
                      parse_constant=lambda _: require(False))


def bind_l2(j, args, current, modern, requested_rules=None):
    cmd, target = args[:2]
    l1, l2 = j['l1'], j['l2']
    state = j['status']
    decisive = state in ('BOUNDED_PASS', 'COUNTEREXAMPLE')
    require(l1['snapshot'] == current)
    if modern:
        require(l1['status'] == j['workspace_status'])
    if l2['status'] == 'NOT_RUN' and state != 'NOT_RUN':
        require(state == l1['status'] and state in ('UNKNOWN', 'STALE', 'REJECT', 'ERROR'))
    else:
        require(l2['status'] == state and l2['snapshot'] == current)
        require(state in ('UNKNOWN', 'NOT_RUN', 'REJECT', 'ERROR', 'BOUNDED_PASS', 'COUNTEREXAMPLE'))
    if 'snapshot' in l2:
        require(l2['snapshot'] == current)
    if decisive:
        require(l1['status'] in (('PASS', 'CONDITIONAL') if modern else ('PASS',)))
        require(valid(SYMBOL, l2['symbol']) and type(l2['seed']) is int and 0 <= l2['seed'] < 2**64)
    mode = l2.get('mode', 'reference')
    require(mode == 'reference' or modern and mode == 'invariant')
    if cmd == 'replay':
        if decisive or 'ce_id' in l2:
            require(l2['ce_id'] == target)
        if decisive or 'scope' in l2:
            require(l2['scope'] == 'saved_sequence_only')
        require('counterexample' not in l2 and 'command' not in l2)
        return

    seed = int(args[args.index('--seed') + 1])
    requested = 'invariant' if '--mode' in args else 'reference'
    if decisive or 'mode' in l2:
        require(mode == requested)
    if decisive or 'symbol' in l2:
        require(l2['symbol'] == target)
    if decisive or 'seed' in l2:
        require(type(l2['seed']) is int and l2['seed'] == seed)
    require(not {'origin_snapshot', 'original_root', 'reproduced', 'different_failure'} & l2.keys())
    if decisive:
        domain = (l2['counterexample'] if state == 'COUNTEREXAMPLE' else l2)['domain']
        require(type(domain['protocol']) is int and domain['protocol'] == (2 if requested == 'invariant' else 1))
        require(('invariant' in domain) == (requested == 'invariant'))
        require(any(op['symbol'] == target for op in domain['ops']))
    if state == 'COUNTEREXAMPLE':
        record = l2['counterexample']
        require('scope' not in l2 and valid(CE, l2['ce_id']))
        flags = ''
        if requested_rules in ('v0.8','v1.0'):
            flags = ' --rules ' + requested_rules + (' --schema core.agent.v3' if modern else '')
        require(l2['command'] == 'cargo core replay ' + l2['ce_id'] + flags + ' --json')
        # The CLI saves a key-sorted, compact UTF-8 JSON record (integer domains).
        encoded = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        require('ce_' + hashlib.sha256(encoded).hexdigest() == l2['ce_id'])
        require(record['symbol'] == target and record['snapshot'] == current)
        require(type(record['seed']) is int and record['seed'] == seed)
        require(record.get('mode', 'reference') == requested)
        require(record['schema'] == ('core.ce.v2' if requested == 'invariant' else 'core.ce.v1'))
    else:
        require(not {'counterexample', 'ce_id', 'command'} & l2.keys())
        if decisive or 'scope' in l2:
            require(l2['scope'] == 'generated_sequences')


def receipt(p, args, schema, requested_rules=None):
    # Bind the private response before projection discards request identifiers.
    j = decode(p.stdout)
    cmd, state = args[0], j['status']
    modern = schema == 'core.agent.v3'
    require(j['command'] == cmd and j['schema'] == schema)
    # Both active selections must echo the negotiated identity.
    if requested_rules is not None:
        require(requested_rules in ('v0.8','v1.0') and j.pop('rules') == requested_rules)
    require(not {'rules', 'selection', 'target', 'seed', 'mode', 'symbol', 'ce_id'} & j.keys())
    require(type(p.returncode) is int and p.returncode in (0, 1, 2, 3))
    if not modern:
        expected = dict(PASS=0, BOUNDED_PASS=0, REJECT=1, COUNTEREXAMPLE=1,
                        UNKNOWN=2, STALE=2, AMBIGUOUS=2, NOT_FOUND=2, NOT_RUN=2, ERROR=3)
        require(expected[state] == p.returncode)
        require(not {'workspace_status', 'waived', 'effective_exit_code', 'strict_exit_code'} & j.keys())
    current = j['snapshot']
    require(valid(SNAPSHOT, current) or
            (current == 'unavailable' and state in ('STALE', 'UNKNOWN', 'ERROR') and p.returncode != 0))
    if '--snapshot' in args:
        # A real STALE receipt intentionally describes another (or unavailable) snapshot.
        require(current == args[args.index('--snapshot') + 1] or
                (state == 'STALE' and p.returncode == 2))
    is_l2 = cmd in ('verify', 'replay')
    require(('l1' in j) == ('l2' in j) == is_l2)
    lookup = cmd in ('query', 'impact')
    found = lookup and state == ('FOUND' if modern else 'PASS')
    require(('result' in j) == found)
    if found:
        require(j['result']['id'] == args[1])
    if is_l2:
        bind_l2(j, args, current, modern, requested_rules)
    elif not modern:
        require(state in ('PASS', 'REJECT', 'UNKNOWN', 'STALE', 'ERROR') or
                lookup and state in ('NOT_FOUND', 'AMBIGUOUS'))
    require(not j.get('waived') or '--advisory' in args)
    return j


def narrow_scope(j, rules):
    # The allow-list alone cannot prove current visibility after a source edit.
    visible = j.pop("public_symbols")
    require(type(visible) is list and all(valid(SYMBOL, x) for x in visible))
    return dict(rules, symbols=set(visible) & rules["symbols"])


def run_v3(argv):
    # The broker owns both argv and schema negotiation on every call.
    source=Path(os.environ['CORE_PUBLIC_POLICY'])
    require(source.is_absolute() and not source.resolve().is_relative_to(Path.cwd().resolve()))
    rules=policy(source,True)
    cmd,*tail=argv
    require(cmd in COMMANDS)
    # Validate the exact identity before invoking Cargo.
    requested = None
    if tail[-2:-1] == ['--rules']:
        require(tail[-1] in ('v0.8','v1.0'))
        requested = tail[-1]
        tail = tail[:-2]
    args=[cmd]
    if cmd!='check':
        name=tail.pop(0)
        require(valid(CE,name) if cmd=='replay' else name in rules['symbols'] or
                cmd=='impact' and name in {'boundary:'+x for x in rules['boundaries']})
        args.append(name)
    if cmd=='verify':
        require(tail[0]=='--seed' and valid('[0-9]{1,20}',tail[1]) and int(tail[1])<2**64)
        args+=tail[:2]
        tail=tail[2:]
        if tail[:2]==['--mode','invariant']:
            args+=tail[:2]
            tail=tail[2:]
    if cmd=='check':
        if tail[:1]==['--advisory']:
            args.append(tail.pop(0))
        grant={k:sorted(rules[k]) for k in ('symbols','bindings','paths','terminals')}
        args.extend(['--operation-policy',json.dumps(grant,separators=(',',':'))])
    if tail:
        require(len(tail)==2 and tail[0]=='--snapshot' and valid(SNAPSHOT,tail[1]))
        args+=tail
    if requested:
        args.append('--public-scope')
    p=subprocess.run(['cargo','core',*args,'--rules',requested or 'v0.8','--schema','core.agent.v3','--json'],
                     stdin=subprocess.DEVNULL,capture_output=True,timeout=300,env=dict(os.environ,CARGO_NET_OFFLINE='true'))
    j = receipt(p, args, 'core.agent.v3', requested or 'v0.8')
    if requested:
        rules = narrow_scope(j, rules)
    view = public_v3(j, rules, p.returncode)
    if requested is not None:
        view['rules'] = requested
    return p.returncode, view


DIFF_REASONS = {
    'regressions': set('NO_ALLOC_REMOVED NO_PANIC_REMOVED OBLIGATION_REMOVED POSTCONDITION_REMOVED '
                       'BINDING_INVALID ADAPTER_REMOVED ADAPTER_REBOUND REFERENCE_REMOVED COVERAGE_REDUCED '
                       'VERIFIED_TO_TRUSTED VERIFIED_TO_REJECT VERIFIED_TO_UNKNOWN NEW_VIOLATION '
                       'TRUST_CHANGED ENTRY_INACTIVE ENTRY_REMOVED CONTRACT_REMOVED PUBLIC_ENTRY_LOST TERMINALS_WIDENED'.split()),
    'additions': set('NO_ALLOC_ADDED NO_PANIC_ADDED OBLIGATION_ADDED POSTCONDITION_ADDED VERIFIED '
                     'ENTRY_ADDED ENTRY_MOVED'.split()),
    'review': {'POSTCONDITION_REVIEW', 'ADAPTER_CONTENT_CHANGED', 'AMBIGUOUS_ENTRY', 'SIGNATURE_REVIEW', 'RESOURCE_REVIEW'},
}


def diff_projection(doc, ids, rules, code, requested):
    """Only approved, visible symbols and fixed labels cross this boundary."""
    states = ('NO_REGRESSION', 'REGRESSION', 'INCOMPARABLE', 'ERROR')
    require(code in range(4) and type(doc['exit_code']) is int and doc['exit_code'] == code)
    require(doc['command'] == 'diff' and doc['schema'] == 'core.diff.v1' and
            doc['rules'] == requested and doc['includes_uncommitted'] is False and doc['status'] == states[code])
    require([doc[key]['commit'] for key in ('base', 'head')] == ids)
    if requested in ('v0.8', 'v1.0'):
        for side in (doc['base'], doc['head']):
            if side.get('snapshot') is not None:
                tools = side['tools']
                require(tools['rules'] == tools['select']['rules'] == requested)
                require(tools['select']['schema'] == 'core.agent.v3')
    require(type(doc['records']) is list and type(doc['incomplete']) is list)
    if code in (0, 1):
        require(doc['records'] and all(valid(SNAPSHOT, doc[k]['snapshot']) for k in ('base','head')))
    if code == 0:
        require(doc['graph_complete'] is True and not doc['incomplete'])
    if code in (2, 3):
        require(doc['incomplete'])
    lines = set()
    loss = False
    for r in doc['records']:
        require(set(r) == {'match', 'before', 'after', 'impact', *DIFF_REASONS})
        if requested in ('v0.8', 'v1.0'):
            for side in ('before', 'after'):
                if r[side] is not None:
                    require(r[side]['behavior']['executed'] is False)
        current = r['before'] if r['before'] is not None else r['after']
        name = current['symbol']
        loss |= bool(r['regressions'])
        for key, allowed in DIFF_REASONS.items():
            require(type(r[key]) is list and set(r[key]) <= allowed)
            if current['public'] is True and name in rules['symbols']:
                lines.update((name, key, value) for value in r[key])
    require((code == 1) == loss)
    return dict(schema='core.diff.v1', view='public', command='diff', status=states[code],
                rules=requested, exit_code=code, includes_uncommitted=False, l2_executed=False,
                changes=[dict(symbol=name, layer=key, reason=value) for name,key,value in sorted(lines)])


def run_diff(argv):
    require(os.environ.get('CORE_AGENT_SCHEMA') == 'core.diff.v1')
    args = argv[1:]
    require(len(args) in (4, 6) and args[0]=='--base' and args[-2]=='--rules')
    require(args[-1] in ('v1.0', 'v0.8'))
    require(len(args)==4 or args[2]=='--head')
    path = Path(os.environ['CORE_PUBLIC_POLICY'])
    root = Path(subprocess.check_output(['git','rev-parse','--show-toplevel'], text=True,
                                        stderr=subprocess.DEVNULL).strip()).resolve()
    require(path.is_absolute() and not path.resolve().is_relative_to(root))
    rules = policy(path, True)
    ids = []
    env = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0', CARGO_NET_OFFLINE='true')
    for ref in (args[1], args[3] if len(args)==6 else 'HEAD'):
        require(valid(r'[a-zA-Z0-9_][a-zA-Z0-9._/~^-]{0,199}', ref))
        p = subprocess.run(['git','--no-replace-objects','rev-parse','--verify','--end-of-options',ref+'^{commit}'],
                           capture_output=True, env=env, timeout=15)
        oid = p.stdout.decode().strip() if not p.returncode else None
        require(oid is None or valid(r'(?:[0-9a-f]{40}|[0-9a-f]{64})',oid))
        ids.append(oid)
    p = subprocess.run(['cargo','core',*argv,'--json'], stdin=subprocess.DEVNULL,
                       capture_output=True, env=env, timeout=300)
    return p.returncode, diff_projection(decode(p.stdout), ids, rules, p.returncode, args[-1])


def run(argv):
    if argv[:1]==["diff"]:return run_diff(argv)
    if os.environ.get("CORE_AGENT_SCHEMA")=="core.agent.v3":return run_v3(argv)
    # No arbitrary Cargo flags or forwarding of parse errors, stderr, or raw stdout.
    requested = argv[-1] if argv[-2:-1] == ["--rules"] else None
    require(requested in (None, "v0.8", "v1.0"))
    source = Path(os.environ.get("CORE_PUBLIC_POLICY", "core-public.json"))
    if requested:
        require(source.is_absolute() and not source.resolve().is_relative_to(Path.cwd().resolve()))
        argv = argv[:-2]
    rules = policy(source)
    command, *rest = argv
    require(command in COMMANDS)
    args = [command]
    if command != "check":
        target = rest.pop(0)
        require(valid(CE, target) if command == "replay" else target in rules["symbols"])
        args.append(target)
    if command == "verify":
        require(rest[:1] == ["--seed"] and valid("[0-9]{1,20}", rest[1]) and int(rest[1]) < 2**64)
        args.extend(rest[:2])
        rest = rest[2:]
    if rest:
        require(len(rest) == 2 and rest[0] == "--snapshot" and valid(SNAPSHOT, rest[1]))
        args.extend(rest)
    version = os.environ.get("CORE_AGENT_SCHEMA", "core.agent.v1")
    require(version in ("core.agent.v1", "core.agent.v2"))
    if version == "core.agent.v2":
        require(command == "check")
        grant = {k: sorted(rules[k]) for k in ("symbols", "bindings", "paths", "terminals")}
        args.extend(["--rules", requested or "v0.8", "--schema", version, "--operation-policy",
                     json.dumps(grant, separators=(",", ":"))])
    else:
        args.extend(["--rules", requested or "v0.8"])
    if requested:
        args.append("--public-scope")
    p = subprocess.run(["cargo", "core", *args, "--json"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=180,
                       env=dict(os.environ, CARGO_NET_OFFLINE="true"))
    raw = receipt(p, args, version, requested or 'v0.8')
    if not requested:
        return p.returncode, project(raw, rules)
    rules = narrow_scope(raw, rules)
    # Preserve only public facts. A snapshot or counterexample identifier
    # changes when a private body changes, even if the public result does not.
    if version == "core.agent.v1":
        raw["diagnostics"] = [
            {"symbol": d["symbol"], "code": d["code"], "severity": d["severity"]}
            for d in raw["diagnostics"] if d.get("symbol") in rules["symbols"]
            and d.get("public_root", True) is True and d.get("source") == "core"
        ]
        if "l2" in raw:
            raw["l2"] = {"status": raw["l2"]["status"]}
    view = project(raw, rules)
    view.pop("snapshot", None)
    view["rules"] = requested
    view["diagnostics"] = canonical(view["diagnostics"])
    return p.returncode, view


if __name__ == "__main__":
    try:
        rc, data = run(sys.argv[1:])
        text = json.dumps(data, ensure_ascii=True)
    except Exception:
        rc, text = 3, '{"schema":"core.public.v1","status":"ERROR","code":"PUBLIC_VIEW_UNAVAILABLE"}'
        if sys.argv[1:2]==["diff"]:
            text=text.replace("core.public.v1","core.diff.v1")
        elif os.environ.get("CORE_AGENT_SCHEMA")=="core.agent.v2" and sys.argv[-2:-1] == ["--rules"]:
            text=text.replace('public.v1','public.v2')
        elif os.environ.get("CORE_AGENT_SCHEMA")=="core.agent.v3":
            text=text.replace('public.v1','public.v3')
    print(text)
    sys.exit(rc)
