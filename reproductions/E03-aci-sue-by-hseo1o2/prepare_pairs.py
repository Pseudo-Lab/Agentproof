"""Prepare 5 pairs in the E03 package. This script never starts model inference."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
import yaml

sys.path.insert(0, str(Path.cwd()))
from scripts import run_experiment as runner

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='http://127.0.0.1:8000/v1')
    parser.add_argument('--name', default='e03-prep')
    args = parser.parse_args()
    url = urlsplit(args.base)
    if args.base != 'http://127.0.0.1:8000/v1' and (
        url.scheme != 'https' or not url.hostname or url.username is not None or
        url.password is not None or url.path != '/v1' or url.query or url.fragment
    ):
        raise ValueError('Use an HTTPS base ending in /v1 without any credentials')
    if not args.name.replace('-', '').isalnum():
        raise ValueError('invalid directory name')
    root = Path('results') / args.name
    root.mkdir(exist_ok=False, parents=True)
    path = Path("configs/reproduction")
    original = runner.load_experiment(path/'main.json')
    smoke = runner.load_experiment(path/'smoke.json')
    config = deepcopy(original)
    config['data'] = smoke['data']
    config['workers'] = 1
    config['overrides']['model']['model_kwargs']['api_base'] = args.base
    config['runs'] = []
    seeds = list(range(42,47))
    methods = {'Base':[], 'SSS G+E':[]}
    for seed in seeds:
        for method in (['Base', 'SSS G+E'] if seed % 2 == 0 else ['SSS G+E', 'Base']):
            stem = 'base' if method == 'Base' else 'sss'
            variant = deepcopy(next(r for r in original['runs'] if r['output'].endswith(f'/{stem}/seed42')))
            if stem == 'sss':
                mounts = variant['mounts']
                mounts['.local-runtime/uv-linux/bin/uv'] = mounts.pop('{uv}')
                mounts['.local-runtime/cpython-3.12.11-linux-x86_64-gnu'] = mounts.pop('{python}')
            variant['overrides']['model']['model_kwargs']['seed'] = seed
            variant['output'] = str(root/stem/f'seed{seed}')
            methods[method].append(variant['output'])
            config['runs'].append(variant)
    config['report']['output'] = str(root/'metrics')
    config['report']['success'].update(seeds=seeds,methods=methods,comparisons=[['SSS G+E','Base']])
    manifest = root/'plan.json'
    manifest.write_text(json.dumps(config,indent=2)+'\n')
    runner.run_pipeline(runner.load_experiment(manifest), prepare_only=True, config_file=manifest)
    for variant in config['runs']:
        folder=Path(variant['output'])
        native=yaml.safe_load((folder/'agent.yaml').read_text())
        kw=native['model']['model_kwargs']
        assert kw['api_base']==args.base and kw['seed']==int(folder.name[4:])
        assert native['model']['model_name']=='openai/google/gemma-4-31B-it-qat-w4a16-ct'
        assert native['agent']['wall_time_limit_seconds']==600
        assert not (folder/'run').exists()
        task,=json.loads((folder/'tasks.json').read_text())
        assert task['instance_id']=='pytest-dev__pytest-5262'
    print('Prepared and checked 10 configurations; 0 model requests.')

if __name__=='__main__':
    main()
