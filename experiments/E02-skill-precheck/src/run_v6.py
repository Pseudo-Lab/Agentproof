"""Paired v6 continuations. Offline check by default. No retry on ambiguous charges."""
import argparse
import copy
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import agent as A
import agent_v5 as V
import tasks as T
from openai_http import HTTPClient, load_key

ROOT = T.EXPERIMENT
IMAGE = 'sha256:2840d77043ec03fb52002ee4f523fbc7a166c9302f706d46d4634474b3993194'
MODEL = 'gpt-5.4-mini-2026-03-17'
CAP = 6.0
CHECK = ('완료하기 전에 스킬의 전제 중 하나가 현재 환경과 다를 때 결과가 달라지는 항목을 찾으세요. '
         '그 항목을 현재 환경의 근거와 실제로 대조하세요. '
         '다르면 결과물을 수정한 뒤 완료하고, 맞으면 그대로 완료하세요. 같은 실행 한도 안에서 수행하세요.')
POST = {'A': V.POST, 'B': CHECK, 'C': CHECK + ' 현재 환경의 근거 파일은 {path}입니다.'}
LOCK = threading.Lock()
STOP = threading.Event()


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(b):
    return hashlib.sha256(b).hexdigest()


def dump(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')
    tmp.replace(path)


def fingerprint(ws):
    return {str(p.relative_to(ws)):digest(p.read_bytes()) for p in sorted(ws.rglob('*')) if p.is_file()}


def plan():
    rng = random.Random(20261222)
    order = []
    for seed in range(2026122301,2026122311):
        pairs = [(t,e) for t in T.TASKS for e in T.ENVS]
        rng.shuffle(pairs)
        for task,env in pairs:
            order.append((task,env,seed,''.join(rng.sample('ABC',3))))
    return order


def python_tool(ws, code):
    name = 'ap-v6-' + uuid.uuid4().hex
    cmd = ['docker','run','-i','--rm','--name',name,'--pull=never','--network=none',
           '--cap-drop=ALL','--security-opt=no-new-privileges','--read-only','--memory=384m',
           '--pids-limit=32','--cpus=1','--user=65534:65534','--ulimit','fsize=1048576:1048576',
           '--tmpfs','/tmp:rw,noexec,nosuid,size=8m','-v',f'{ws}:/work:ro',
           '-v',f'{ws}/output:/work/output:rw','-w','/work','--entrypoint','python3',IMAGE,'-BIS','-']
    try:
        p = subprocess.run(cmd,input=code,capture_output=True,text=True,timeout=30)
    except subprocess.TimeoutExpired:
        subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=15)
        return 'ERROR: 30초 시간 초과'
    if p.returncode in (125,126,127):
        raise RuntimeError('Docker infrastructure error')
    if any(f.is_symlink() or not (f.is_file() or f.is_dir()) for f in (ws/'output').rglob('*')):
        raise RuntimeError('unsafe artifact')
    return (f'exit={p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}')[:6000]


class Ledger:
    def __init__(self, folder, key, prior=0.):
        self.prior = prior
        self.folder, self.key = folder, key
        self.known = self.unknown = self.reserved = 0.
        self.n = 0

    def request(self, tag, kw, timeout):
        upper = (150000*.75+kw['max_output_tokens']*4.5)/1e6
        with LOCK:
            if STOP.is_set() or self.prior+self.known+self.unknown+self.reserved+upper > CAP:
                STOP.set()
                raise RuntimeError('budget_or_stopped')
            self.n += 1
            num = self.n
            self.reserved += upper
            self.log(num,tag,'reserve',upper)
        try:
            resp = HTTPClient(self.key,timeout_s=timeout).create(**kw)
            u = resp.usage
            if not u.input_tokens or resp.raw_model != MODEL:
                raise ValueError('usage/model')
            cost = (u.input_tokens*.75+u.output_tokens*4.5)/1e6
            if cost > upper:
                raise ValueError('cost bound')
        except Exception as exc:
            STOP.set()
            with LOCK:
                self.reserved -= upper
                self.unknown += upper
                label = re.search(r'HTTP [0-9]+|curl exit [0-9]+',str(exc))
                why = label[0] if label else type(exc).__name__
                self.log(num,tag,why,upper)
                print('API stop',tag,why,flush=True)
            raise RuntimeError('unsettled_request') from None
        with LOCK:
            self.reserved -= upper
            self.known += cost
            self.log(num,tag,'settled',cost)
        return resp

    def log(self,num,tag,event,cost):
        with (self.folder/'ledger.jsonl').open('a') as f:
            f.write(json.dumps(dict(n=num,tag=tag,event=event,usd=cost,utc=now()))+'\n')


def stage(ledger, tag, ws, task, history=None, arm=None):
    items = copy.deepcopy(history) if history else [dict(role='user',content=V.TASK_PROMPT)]
    start = len(items)
    if arm:
        items.append(dict(role='developer',content=POST[arm].format(path=T.EVIDENCE_PATH[task])))
    skill = T.skill_path(task).read_text()
    begin = time.monotonic()
    tokens = [0,0,0]
    tools = requests = 0
    stop = 'limit'
    reads = []
    hook = False
    while requests<20 and tools<20:
        timeout = 300-(time.monotonic()-begin)
        remaining = min(4096,20000-tokens[1])
        if timeout<=0 or remaining<256: break
        kw = dict(model=MODEL,instructions=A.SYSTEM_PROMPT,input=items,tools=A.TOOLS,
                  reasoning={'effort':'low'},store=False,include=['reasoning.encrypted_content'],
                  parallel_tool_calls=False,max_output_tokens=remaining)
        if not arm and not requests:
            kw['tool_choice'] = {'type':'function','name':'read_skill'}
        if tokens[0]+len(json.dumps(kw,ensure_ascii=False).encode())+8192>150000: break
        try:
            res = ledger.request(tag,kw,min(180,timeout))
        except RuntimeError as err:
            stop = str(err)
            break
        requests += 1
        tokens[0] += res.usage.input_tokens
        tokens[1] += res.usage.output_tokens
        tokens[2] += getattr(getattr(res.usage,'input_tokens_details',None),'cached_tokens',0) or 0
        items.extend(res.output)
        if res.status!='completed':break
        calls = [x for x in res.output if x['type']=='function_call']
        if not calls:
            if any(x['type']=='message' for x in res.output):stop='complete'
            break
        call, = calls
        args = json.loads(call['arguments'])
        name = call['name']
        if name=='run_python':
            result = python_tool(ws,args['code'])
        else:
            result = A.execute_tool(name,args,ws,skill)
        if name=='read_file' and not result.startswith('ERROR:'):
            reads.append(str(Path(args['path'])))
        tools += 1
        items.append(dict(type='function_call_output',call_id=call['call_id'],output=result))
        if name=='read_skill' and not arm and not hook:
            items.append(dict(role='developer',content=V.NEUTRAL_PRE))
            hook=True
    meta = dict(stop=stop,requests=requests,tools=tools,reads=reads,elapsed_s=time.monotonic()-begin,
                input_tokens=tokens[0],output_tokens=tokens[1],cached=tokens[2],
                usd=(tokens[0]*.75+tokens[1]*4.5)/1e6)
    return items,meta,[A._trace_view(x) for x in items[start:]]


def save(folder,ws,task,env,seed,meta,trace):
    folder.mkdir()
    meta.update(V.diagnose(task,env,seed,ws))
    meta['success']=meta['stop']=='complete' and meta['target_pass']
    meta['files']=fingerprint(ws)
    shutil.copytree(ws/'output',folder/'output')
    dump(folder/'trace.json',trace)
    dump(folder/'metrics.json',meta)


def block(ledger,spec):
    if STOP.is_set():return
    task,env,seed,arms = spec
    tid = f'{task}-{env}-{seed}'
    folder = ledger.folder/tid
    folder.mkdir()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ws = T.build_workspace(task,env,'L3',seed,Path(tmp).resolve()/'draft')
            (ws/'task.md').write_text(V.TASK_PROMPT+'\n')
            (ws/'output').chmod(0o777)
            history,base,trace = stage(ledger,tid+'/draft',ws,task)
            save(folder/'draft',ws,task,env,seed,base,trace)
            row=dict(id=tid,task=task,env=env,seed=seed,draft=base,branches={})
            if base['stop']=='complete':
                for arm in arms:
                    if STOP.is_set():break
                    fork = shutil.copytree(ws,ws.parent/arm)
                    for p in (fork/'output').rglob('*'):p.chmod(0o777 if p.is_dir() else 0o666)
                    require(fingerprint(fork)==base['files'])
                    _,meta,trail = stage(ledger,tid+'/'+arm,fork,task,history,arm)
                    save(folder/arm,fork,task,env,seed,meta,trail)
                    row['branches'][arm]=meta
            dump(folder/'block.json',row)
            with LOCK:
                print(tid,base['stop'],len(row['branches']),ledger.n,round(ledger.known,5),flush=True)
    except Exception as e:
        STOP.set()
        print('block error',tid,type(e).__name__,flush=True)
        raise


def require(ok):
    if not ok:raise ValueError('v6 integrity check')


def check():
    with tempfile.TemporaryDirectory() as tmp:
        ws=T.build_workspace('events','E1','L3',2026122301,Path(tmp).resolve()/'ws')
        (ws/'output').chmod(0o777)
        result=python_tool(ws,"import zoneinfo,csv,json;print(zoneinfo.ZoneInfo('Asia/Seoul'));open('output/check','w').write('ok')")
        print(result[:350])
        require((ws/'output/check').read_text()=='ok')
        require('exit=0' in python_tool(ws,"open('output/check','w').write('new')"))
        require("exit=1" in python_tool(ws,"open('task.md','w').write('bad')"))
    require(len(plan())==len(set(x[:3] for x in plan()))==60)
    print('Docker and plan OK')


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--real',action='store_true')
    ap.add_argument('--env-file',type=Path,default=ROOT.parents[1]/'.env')
    args=ap.parse_args()
    check()
    if not args.real:sys.exit()
    key=load_key(args.env_file)
    parent=ROOT/'results/v6'
    previous=sorted(parent.glob('paired-*'))
    prior=0.
    for old in previous:
        m=json.loads((old/'manifest.json').read_text())
        if m.get('known') != 0 or not m.get('stopped') or m.get('pending') != 0:
            raise SystemExit('Existing data or unclosed ledger. No duplicate run.')
        prior+=m['unknown']
    if prior>=CAP:raise SystemExit('No available budget')
    folder=parent/f'paired-{len(previous)+1:03d}'
    folder.mkdir(parents=True,exist_ok=False)
    sources=['src/'+f+'.py' for f in ['agent','agent_v5','tasks','openai_http','run_v6']]+['analysis/V6_PROTOCOL.md']+['skills/'+t+'/SKILL.md' for t in T.TASKS]
    manifest=dict(start=now(),model=MODEL,effort='low',mode='real',price_per_million=[.75,4.5],cap=CAP,prior_upper_usd=prior,
                  order=plan(),post=POST,image=IMAGE,hashes={k:digest((ROOT/k).read_bytes()) for k in sources})
    dump(folder/'manifest.json',manifest)
    ledger=Ledger(folder,key,prior)
    try:
        block(ledger,plan()[0])
        if not STOP.is_set():
            with ThreadPoolExecutor(8) as pool:list(pool.map(lambda x:block(ledger,x),plan()[1:]))
    finally:
        manifest.update(end=now(),known=ledger.known,unknown=ledger.unknown,pending=ledger.reserved,
                        calls=ledger.n,blocks=len(list(folder.glob('*/block.json'))),stopped=STOP.is_set())
        dump(folder/'manifest.json',manifest)
    if STOP.is_set(): sys.exit(2)
