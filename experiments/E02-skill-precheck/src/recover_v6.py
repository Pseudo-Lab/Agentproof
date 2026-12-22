"""Resume only blocks interrupted by an infrastructure stop, in frozen order."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import json
from pathlib import Path
import run_v6 as R


def complete(folder):
    if not (folder/'block.json').exists():return False
    data=json.loads((folder/'block.json').read_text())
    stages=[data['draft'],*data['branches'].values()]
    return len(stages)==4 and all(x['stop'] not in ('unsettled_request','budget_or_stopped') for x in stages)


def pending(parent):
    sources=sorted(parent.glob('paired-*'))
    first=json.loads((parent/'paired-002/manifest.json').read_text())
    assert first['stopped'] and first['order']==[list(x) for x in R.plan()]
    for f,digest in first['hashes'].items():
        if R.digest((R.ROOT/f).read_bytes())!=digest:raise ValueError(f)
    prior=0
    for path in sources:
        m=json.loads((path/'manifest.json').read_text())
        if not m['stopped'] or m['pending']!=0:raise ValueError('run not interrupted or unresolved')
        prior+=m['known']+m['unknown']
    specs=[s for s in R.plan() if not any(complete(path/'{}-{}-{}'.format(*s[:3])) for path in sources)]
    return specs,prior,first,parent/f'paired-{len(sources)+1:03d}'


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--real', action='store_true')
    parser.add_argument('--env-file', type=Path,required=True)
    args=parser.parse_args()
    specs,prior,m,folder=pending(R.ROOT/'results/v6')
    print('Interrupted blocks:',len(specs),'Prior budget upper:',prior)
    if not args.real or not specs or prior>=R.CAP:raise SystemExit()
    R.check()
    key=R.load_key(args.env_file)
    folder.mkdir(exist_ok=False)
    ledger=R.Ledger(folder,key,prior)
    for k in ('end','known','unknown','pending','calls','blocks','stopped'):m.pop(k)
    m.update(order=specs,prior_upper_usd=prior,start=R.now(),recovery=True)
    m['hashes']['src/recover_v6.py']=R.digest(Path(__file__).read_bytes())
    R.dump(folder/'manifest.json',m)
    try:
        with ThreadPoolExecutor(4) as pool:list(pool.map(lambda x:R.block(ledger,x),specs))
    finally:
        m.update(end=R.now(),known=ledger.known,unknown=ledger.unknown,pending=ledger.reserved,
                 calls=ledger.n,blocks=len(list(folder.glob('*/block.json'))),stopped=R.STOP.is_set())
        R.dump(folder/'manifest.json',m)
    if R.STOP.is_set():raise SystemExit(2)
