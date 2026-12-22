"""Read-only comparison of the three v6 branches, using the frozen drafts as pairs."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import tasks as T


def contrast(rows, x, y):
    a = sum(r[x]['success'] and not r[y]['success'] for r in rows)
    b = sum(r[y]['success'] and not r[x]['success'] for r in rows)
    n = a+b
    return dict(n=len(rows), gain=a, loss=b,
                pp=round(100*(a-b)/len(rows), 3) if rows else None,
                p=min(1.,2*sum(math.comb(n,i) for i in range(min(a,b)+1))/2**n) if rows else None)


def summary(rows):
    wrong = [r for r in rows if not r['draft']['success']]
    correct = [r for r in rows if r['draft']['success']]
    arms = {}
    for c in 'ABC':
        arms[c] = dict(
            success=sum(r[c]['success'] for r in rows),
            repaired=sum(r[c]['success'] for r in wrong),
            damaged=sum(r[c]['stop']=='complete' and not r[c]['success'] for r in correct),
            incomplete_on_good=sum(r[c]['stop']!='complete' for r in correct),
            incomplete=sum(r[c]['stop']!='complete' for r in rows),
            read_on_wrong=sum(T.EVIDENCE_PATH[r['task']] in r[c]['reads'] for r in wrong),
            tools_on_wrong=sum(r[c]['tools']>0 for r in wrong),
            changed_on_wrong=sum(r[c]['files']!=r['draft']['files'] for r in wrong),
            tools=sum(r[c]['tools'] for r in rows),
            input_tokens=sum(r[c]['input_tokens'] for r in rows),
            output_tokens=sum(r[c]['output_tokens'] for r in rows),
            usd=round(sum(r[c]['usd'] for r in rows),9))
    return dict(n=len(rows), first_wrong=len(wrong), first_correct=len(correct), arms=arms,
                repairs={x+'-'+y:contrast(wrong,x,y) for x,y in ('BA','CB','CA')})


def included(folder):
    """Index by original input ID. Recover interrupted blocks only, without pooling repeats."""
    selected={}
    for run in sorted(folder.parent.glob('paired-*')):
        if run.name < folder.name:continue
        for path in run.glob('*/block.json'):
            data=json.loads(path.read_text())
            stages=[data['draft'],*data['branches'].values()]
            if len(stages)!=4 or any(m['stop'] in ('unsettled_request','budget_or_stopped') for m in stages):continue
            if data['id'] in selected:raise ValueError('duplicate complete block')
            selected[data['id']]=run
    return selected


def analyze(folder):
    selected=included(folder)
    manifest=json.loads((folder/'manifest.json').read_text())
    expected={f'{t}-{e}-{s}':order for t,e,s,order in manifest['order']}
    rows=[]
    missing=[]
    for tid,order in expected.items():
        path=selected.get(tid,folder)/tid/'block.json'
        if not path.is_file():
            missing.append(tid)
            continue
        data=json.loads(path.read_text())
        if data['draft']['stop']!='complete' or list(data['branches'])!=list(order):
            missing.append(tid)
            continue
        row={**data,**data['branches']}
        if data['id']!=tid:raise ValueError(tid)
        for arm in ['draft',*order]:
            metrics=row[arm]
            d=path.parent/arm
            if json.loads((d/'metrics.json').read_text())!=metrics:raise ValueError(d)
            actual={str(f.relative_to(d)):hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in (d/'output').rglob('*') if f.is_file()}
            if actual!={k:v for k,v in metrics['files'].items() if k.startswith('output/')}:
                raise ValueError(d)
            ok=T.grade(data['task'],data['env'],data['seed'],d)[0]
            if ok!=metrics['target_pass'] or metrics['success']!=(ok and metrics['stop']=='complete'):
                raise ValueError(d)
        rows.append(row)
    if not rows:raise ValueError('No paired data available')
    out={'missing_blocks':missing,'n':len(rows),'all':summary(rows),
         'usd_drafts':round(sum(r['draft']['usd'] for r in rows),9)}
    for env in T.ENVS:
        subset=[r for r in rows if r['env']==env]
        out[env]=summary(subset)
        out[env]['tasks']={t:summary([r for r in subset if r['task']==t]) for t in T.TASKS}
    if not missing and not manifest['stopped']:
        total=out['usd_drafts']+sum(a['usd'] for a in out['all']['arms'].values())
        if not math.isclose(total,manifest['known'],abs_tol=1e-7):raise ValueError('cost mismatch')
    return out


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    print(json.dumps(analyze(args.folder),indent=2))
