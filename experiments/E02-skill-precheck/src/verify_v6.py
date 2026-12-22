"""Offline checks for a complete paired study and export of auditable trial rows."""
import argparse
import csv
import hashlib
import io
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import analyze_v6 as analysis
import tasks as T

ROOT = T.EXPERIMENT


def check(condition, note):
    if not condition:
        raise ValueError(note)


def ledger(folder):
    meta = json.loads((folder/'manifest.json').read_text())
    check(meta['mode']=='real' and 'end' in meta, 'expected a finished real run')
    for key, digest in meta['hashes'].items():
        check(hashlib.sha256((ROOT/key).read_bytes()).hexdigest()==digest, key)
    costs = defaultdict(list)
    pending = {}
    unknown=0.
    for line in (folder/'ledger.jsonl').read_text().splitlines():
        entry = json.loads(line)
        i,tag = entry['n'],entry['tag']
        if entry['event']=='reserve':
            check(i not in pending, i)
            pending[i]=tag
        else:
            check(pending.pop(i)==tag, i)
            if entry['event']!='settled':
                check(entry['event']=='HTTP 503',i)
                unknown+=entry['usd']
                continue
            costs[tag].append(entry['usd'])
    check(not pending and meta['pending']==0 and meta['unknown']==unknown, 'unsettled calls')
    check(meta['known']+meta['prior_upper_usd']<=meta['cap'], 'budget')
    check(sum(map(len,costs.values()))+int(unknown>0)==meta['calls'],folder)
    check(math.isclose(sum(map(sum,costs.values())),meta['known']),folder)
    return meta,costs


def verify(folder):
    selected=analysis.included(folder)
    runs={p:ledger(p) for p in sorted(folder.parent.glob('paired-*')) if p.name>=folder.name}
    meta=runs[folder][0]
    upper=meta['prior_upper_usd']
    for m,_ in runs.values():
        check(math.isclose(m['prior_upper_usd'],upper),'prior')
        upper+=m['known']+m['unknown']
        check(m['post']==meta['post'] and m['model']==meta['model'],'configuration')
    result = analysis.analyze(folder)
    check(not result['missing_blocks'] and result['n']==meta['blocks']==60, 'incomplete pairs')
    matrix = []
    for task,env,seed,order in meta['order']:
        tid = f'{task}-{env}-{seed}'
        check(sorted(order)==list('ABC'), tid)
        source=selected[tid]
        check([task,env,seed,order] in runs[source][0]['order'],tid)
        costs=runs[source][1]
        fields = dict(run=source.name,id=tid,task=task,env=env,seed=seed,order=order)
        target = T.OUTPUT_FILE[task]
        for arm in ['draft','A','B','C']:
            tag = tid+'/'+arm
            d = source/tag
            m = json.loads((d/'metrics.json').read_text())
            trace = json.loads((d/'trace.json').read_text())
            if arm!='draft':
                check(trace[0]==dict(role='developer',content=meta['post'][arm].format(
                    path=T.EVIDENCE_PATH[task])),tag)
            check(not any('encrypted_content' in item for item in trace),tag)
            check(m['tools']==sum(x.get('type')=='function_call' for x in trace),tag)
            cost = costs.pop(tag)
            check(len(cost)==m['requests'] and math.isclose(sum(cost),m['usd'],abs_tol=1e-10),tag)
            listed = sum(a*b for a,b in zip(meta['price_per_million'],
                         [m['input_tokens'],m['output_tokens']]))/1e6
            check(math.isclose(m['usd'],listed,abs_tol=1e-10),tag)
            check(T.grade(task,T._other(env),seed,d)[0]==m['other_pass'],tag)
            check(T.grade(task,env,seed,d)[1]==m['reason'],tag)
            fields.update({arm+'_'+key:m[key] for key in (
                'stop','success','other_pass','reason','tools','requests',
                'input_tokens','output_tokens','cached','usd')})
            fields[arm+'_read']=T.EVIDENCE_PATH[task] in m['reads']
            fields[arm+'_hash']=m['files'].get(target)
            if arm!='draft':
                fields[arm+'_changed']=fields[arm+'_hash']!=fields['draft_hash']
        matrix.append(fields)
    omitted=0.
    unused=0
    for path,(manifest,costs) in runs.items():
        for tag, charges in costs.items():
            tid=tag.split('/')[0]
            check(selected[tid]!=path,tag)
            omitted+=sum(charges)
            unused+=len(charges)
    result['billing']=dict(upper_usd=round(upper,9),interrupted_settled_usd=round(omitted,9),
        all_settled_usd=round(sum(m['known'] for m,_ in runs.values()),9),
        complete_blocks_usd=round(sum(m['known'] for m,_ in runs.values())-omitted,9),
        by_run=dict(Counter(p.name for p in selected.values())))
    check(Counter((r['task'],r['env']) for r in matrix)==
          Counter({(t,e):10 for t in T.TASKS for e in T.ENVS}), 'balance')
    check(len({r['seed'] for r in matrix})==10,'input seeds')
    totals={k:sum(r[a+'_'+k] for r in matrix for a in ('draft','A','B','C'))
            for k in ('requests','input_tokens','output_tokens','cached')}
    check(totals['requests']+unused==sum(m['calls']-int(m['unknown']>0) for m,_ in runs.values()),'call totals')
    result['usage']=totals
    buf=io.StringIO()
    writer=csv.DictWriter(buf,fieldnames=list(matrix[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(matrix)
    return {'paired_summary.json':json.dumps(result,indent=2)+'\n','paired_trials.csv':buf.getvalue()}


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('folder',type=Path)
    ap.add_argument('--write',action='store_true')
    args=ap.parse_args()
    for name,text in verify(args.folder).items():
        file=args.folder/name
        if args.write:
            file.write_text(text)
        else:
            check(file.read_text()==text, name)
    print('Verified 60 shared drafts, 180 branches, source hashes, grades and ledger.')
