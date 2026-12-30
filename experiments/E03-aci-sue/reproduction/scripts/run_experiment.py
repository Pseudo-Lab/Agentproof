"""Run a JSON or YAML experiment through the native mini runner."""
import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import shlex
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

import yaml

from minisweagent.config import get_config_from_spec, get_config_path
from minisweagent.environments.docker import DockerEnvironment
from minisweagent.run.benchmarks.swebench import get_sb_environment, get_swebench_docker_image_name
from minisweagent.utils.serialize import recursive_merge

ROOT = Path(__file__).resolve().parents[1]
DATASETS = ROOT / 'configs/datasets'
PUBLIC_FIELDS = ('instance_id', 'repo', 'base_commit', 'problem_statement', 'image_name')


def path(value, output=None, *, workspace=ROOT):
    if output is not None:
        value = str(value).replace('{run}', str(output))
    return (workspace / Path(value).expanduser()).resolve()


def read(p):
    return json.loads(Path(p).read_text())


def load_experiment(path, *, load=None):
    """Resolve relative file#profile references before handing settings to mini."""
    def resolve(file, profile=None, chain=()):
        file = file.resolve()
        source = (file, profile)
        if source in chain:
            raise ValueError(f"Experiment config inheritance cycle at {file}#{profile or ''}")
        decode = json.loads if file.suffix.lower() == '.json' else yaml.safe_load
        document = load(file) if load else decode(file.read_text())
        return expand(dict(document[profile] if profile else document), file, (*chain, source))

    def expand(config, file, chain):
        if 'runs' in config:
            config['runs'] = [expand(dict(run), file, chain) for run in config['runs']]
        if parent := config.pop('extends', None):
            parent_file, _, profile = parent.partition('#')
            base = resolve(file.parent / parent_file if parent_file else file, profile, chain)
            return recursive_merge(base, config)
        return config

    return resolve(Path(path))


def sha(p):
    with Path(p).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def remove_environment(environment):
    if isinstance(environment, DockerEnvironment) and environment.container_id:
        subprocess.run([environment.config.executable, 'rm', '-f', environment.container_id],
                       check=True, stdout=subprocess.DEVNULL, timeout=60)
        environment.container_id = None
    elif cleanup := getattr(environment, 'cleanup', None):
        cleanup()


def tasks(config, *, workspace=ROOT):
    if isinstance(config, str):
        preset = DATASETS / f'{config}.json'
        if not config.isidentifier() or not preset.is_file():
            available = ', '.join(p.stem for p in sorted(DATASETS.glob('*.json')))
            raise ValueError(f'Unknown task set {config!r}; available: {available}')
        config = read(preset)
    if 'source' in config:
        source = path(config['source'], workspace=workspace)
        rows = ([json.loads(line) for line in source.read_text().splitlines() if line.strip()]
                if source.suffix == '.jsonl' else read(source))
    else:
        from datasets import load_dataset

        rows = load_dataset(config['dataset'], name=config.get('name'),
                            split=config.get('split', 'test'), revision=config.get('revision'))
    by_id = {row['instance_id']: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError('duplicate task IDs in source')
    ids = config.get('ids')
    if selection := config.get('selection'):
        selected = read(path(selection, workspace=workspace))
        if isinstance(selected, dict):
            selected = selected.get('task_ids', selected.get('instances'))
        if not isinstance(selected, list):
            raise ValueError('selection must contain a list of task IDs or instance records')
        ids = [item['instance_id'] if isinstance(item, dict) else item for item in selected]
    ids = list(by_id) if ids is None else ids
    if not ids or len(set(ids)) != len(ids) or set(ids) - by_id.keys():
        raise ValueError('selection must contain distinct, known task IDs')
    result = []
    for iid in ids:
        original = by_id[iid]
        row = {key: original[key] for key in PUBLIC_FIELDS if key != 'image_name'}
        if image := original.get('image_name') or original.get('docker_image'):
            row['image_name'] = image
        if '<shared_search_observations>' in row['problem_statement']:
            raise ValueError('full solves require original issues, not search handoffs')
        result.append(row)
    return result


def docker_executable(native):
    environment = native.get('environment', {})
    if environment.get('environment_class', 'docker') in ('docker', f'{DockerEnvironment.__module__}.DockerEnvironment'):
        return environment.get('executable', os.environ.get('MSWEA_DOCKER_EXECUTABLE', 'docker'))


def prepare_index(index, rows, output, *, workspace, workers, executable):
    if directory := index.get('directory'):
        return path(directory, output, workspace=workspace)
    if executable is None:
        raise ValueError('index compilation needs a Docker-compatible executable or index.directory')
    bundle = frozen_source(path(index['bundle'], workspace=workspace), output / 'frozen', workspace)
    identity = json.loads(subprocess.check_output(
        [sys.executable, '-c', 'import json, impact_tests; print(json.dumps(impact_tests.tools_identity()))'],
        cwd=bundle, text=True))
    measurements = str(path(index['measurements'], workspace=workspace))
    version = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    cache = path(index['cache'], workspace=workspace) / version
    cache.mkdir(parents=True, exist_ok=True)

    options = {'cwd': index.get('cwd', '/testbed'), 'interpreter': ['bash', '-c'],
               'timeout': index.get('timeout', 300), 'executable': executable}
    mounts = [(bundle, '/bundle,readonly'), (cache, '/compiled')]
    python = 'python'
    if interpreter := index.get('python'):
        mounts.append((path(interpreter, workspace=workspace), '/opt/aci-python,readonly'))
        python = '/opt/aci-python/bin/python3.12'
    compile_command = shlex.join([index.get('python_command', python), '/bundle/impact_tests.py', 'compile', '/measurement'])

    def prepare(row):
        iid = row['instance_id']
        measurement = Path(measurements.replace('{instance_id}', iid))
        record = read(measurement / 'preparation.json')
        if record['base_commit'] != row['base_commit']:
            raise ValueError(f'{iid}: measurement base differs from task')
        provenance = {name: sha(measurement / name) for name in
                      ('preparation.json', 'profile.json', 'trace-config.json', 'prepare.log')}
        target = cache / iid / 'index.json'
        if not target.exists():
            args = ['--rm', '--label', f'aci.experiment={output}']
            for source, destination in [*mounts, (measurement, '/measurement,readonly')]:
                args += ['--mount', f'type=bind,src={source},target={destination}']
            env = {k: v for k, v in record['environment']['env'].items() if v is not None}
            env.update({'BASH_ENV': '/root/.bashrc', **index.get('environment', {})})
            environment = DockerEnvironment(image=get_swebench_docker_image_name(row),
                                            env=env, run_args=args, **options)
            command = (f"git reset --hard {shlex.quote(row['base_commit'])} && git clean -fd && "
                       f'{compile_command} {shlex.quote("/compiled/" + iid)} --index-only')
            check_environment(environment, command)
        expected = {'tools': identity, 'base_commit': row['base_commit'], 'measurement_artifacts': provenance}
        actual = read(target)
        if any(actual[field] != value for field, value in expected.items()):
            raise ValueError(f'{iid}: cached index provenance differs; choose another cache')

    with locked(cache / '.lock'), ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(prepare, rows))
    return cache


def legacy_server(config):
    return bool(config and 'executable' in config and 'command' not in config)


def frozen_source(source, frozen, workspace):
    if frozen is not None and source.is_relative_to(workspace):
        captured = frozen / source.relative_to(workspace)
        if captured.exists():
            return captured
    return source


def merge_native(config, workspace, frozen=None):
    layers = []
    for spec in config.get('configs', ()):
        if '=' not in spec:
            candidate = path(spec, workspace=workspace)
            original = get_config_path(candidate if candidate.with_suffix('.yaml').is_file() else spec).resolve()
            spec = frozen_source(original, frozen, workspace)
        layers.append(get_config_from_spec(spec))
    return recursive_merge(*layers, config.get('overrides', {}))


def snapshot_code(sources, output, workspace):
    frozen = output / 'frozen'
    if not sources or frozen.exists():
        return
    temporary = output / '.snapshot'
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir()
    for source in sources:
        src = path(source, workspace=workspace)
        if output.is_relative_to(src):
            raise ValueError(f'snapshot source contains the output directory: {src}')
        dst = temporary / src.relative_to(workspace)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns('.venv', '__pycache__', '*.pyc'))
        else:
            shutil.copy2(src, dst)
    temporary.rename(frozen)


def configure_environment(native, config, output, rows, workspace, index_provider):
    executable = docker_executable(native)
    mounts = config.get('mounts', {})
    if not executable:
        if mounts or config.get('docker_args'):
            raise ValueError('Docker mounts and docker_args require the Docker environment')
        return
    cache = None
    if '{index}' in mounts:
        if not (index := config.get('index')):
            raise ValueError('the {index} mount requires an index configuration')
        cache = index_provider(index, rows, output, workspace=workspace,
                               workers=config.get('preparation_workers', 1), executable=executable)
    environment = native.setdefault('environment', {})
    replace_args = legacy_server(config.get('server')) and 'mounts' in config
    args = ['--rm'] if replace_args else list(environment.get('run_args', ['--rm']))
    args += ['--label', f'aci.experiment={output}', *config.get('docker_args', ())]
    for source, destination in mounts.items():
        if source == '{index}':
            src = cache
        elif source == '{python}':
            src = Path(sys.base_prefix).resolve()
        elif source == '{uv}':
            uv = shutil.which('uv')
            if uv is None:
                raise FileNotFoundError('uv is required for the configured {uv} mount')
            src = Path(uv).resolve()
        else:
            src = path(source, output, workspace=workspace)
        if not src.exists():
            raise FileNotFoundError(src)
        args += ['--mount', f'type=bind,src={src},target={destination},readonly']
    environment['run_args'] = args


def prepare(config, output, resume, *, workspace=ROOT, task_loader=tasks, index_provider=prepare_index):
    config = active_settings(config)
    saved = output / 'experiment.yaml'
    pending = output / '.preparing.yaml'
    checkpoint = saved if saved.exists() else pending
    if checkpoint.exists():
        previous = active_settings(yaml.safe_load(checkpoint.read_text()))
        if not resume or (previous | {'data': config['data']}) != config:
            raise ValueError('output exists: use --resume with the same config, or a new output')
        if previous.get('data') != config.get('data'):
            if not isinstance(config['data'], str):
                raise ValueError('output exists: use --resume with the same config, or a new output')
            old_rows = (read(output / 'tasks.json') if checkpoint == saved else
                        task_loader(previous['data'], workspace=workspace))
            if task_loader(config['data'], workspace=workspace) != old_rows:
                raise ValueError('output exists: the selected tasks changed; use a new output')
        if checkpoint == saved:
            return read(output / 'tasks.json'), yaml.safe_load((output / 'agent.yaml').read_text())
    else:
        if (output / 'frozen').exists():
            raise ValueError('unrecognized existing snapshot; use a new output')
        pending.write_text(yaml.safe_dump(config, sort_keys=False))
    snapshot_code(config.get('snapshot'), output, workspace)
    native = merge_native(config, workspace, output / 'frozen')
    rows = task_loader(config['data'], workspace=workspace)
    server = config.get('server') or {}
    api_base = server.get('api_base')
    if legacy_server(server):
        api_base = api_base or f"http://127.0.0.1:{server['port']}/v1"
    if api_base:
        native.setdefault('model', {}).setdefault('model_kwargs', {})['api_base'] = api_base
    if (context_limit := config.get('context_limit')) is not None:
        if not isinstance(context_limit, int) or isinstance(context_limit, bool) or context_limit < 1:
            raise ValueError('context_limit must be a positive token count')
        native.setdefault('environment', {}).setdefault('env', {})['ACI_CONTEXT_LIMIT'] = str(context_limit)
    agent = native.get('agent', {})
    if 'edit_audit_dir' in agent:
        agent['edit_audit_dir'] = str(path(agent['edit_audit_dir'], output, workspace=workspace))
    configure_environment(native, config, output, rows, workspace, index_provider)
    (output / 'data').mkdir(exist_ok=True)
    (output / 'data/test.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    (output / 'tasks.json').write_text(json.dumps(rows))
    (output / 'agent.yaml').write_text(yaml.safe_dump(native, sort_keys=False))
    if server_config := server.get('config'):
        shutil.copy2(path(server_config, workspace=workspace), output / 'server.yaml')
    pending.replace(saved)
    return rows, native


def active_settings(config):
    if '{index}' in config.get('mounts', {}):
        return config
    return {key: value for key, value in config.items() if key != 'index'}


def check_environment(environment, command, *, require_empty=False):
    try:
        result = environment.execute({'command': command})
        if result['returncode'] or (require_empty and result['output'].strip()):
            raise RuntimeError(f'{command}: {result}')
    finally:
        remove_environment(environment)


@contextmanager
def locked(lock_path, *, nonblocking=False):
    with lock_path.open('w') as lock:
        flags = fcntl.LOCK_EX | fcntl.LOCK_NB if nonblocking else fcntl.LOCK_EX
        fcntl.flock(lock, flags)
        yield


def spawn(command, cwd, log_path, env):
    with log_path.open('a') as log:
        return subprocess.Popen(command, cwd=cwd, env=env, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)


def start_server(config, output, *, workspace=ROOT):
    gpu, port = config['gpu'], config['port']
    allowed = config.get('allowed_gpus', (2, 3))
    if gpu not in allowed:
        raise ValueError(f'physical GPU {gpu} is outside the configured allowlist {list(allowed)}')
    state = subprocess.check_output(['nvidia-smi', '-i', str(gpu),
        '--query-gpu=memory.used', '--format=csv,noheader,nounits'], text=True)
    if int(state.strip()) > config.get('max_gpu_memory_used_mb', 128):
        raise RuntimeError(f'GPU {gpu} is occupied; existing jobs are preserved')
    with socket.socket() as check:
        check.bind(('127.0.0.1', port))
    env = dict(os.environ, HF_HUB_OFFLINE='1', HF_DATASETS_OFFLINE='1', VLLM_BATCH_INVARIANT='0')
    env.pop('CUDA_VISIBLE_DEVICES', None)
    cache = path(config['cache'], workspace=workspace)
    for key, directory in [('VLLM_CACHE_ROOT', 'vllm'), ('XDG_CACHE_HOME', 'xdg'),
            ('TRITON_CACHE_DIR', 'triton'), ('TORCHINDUCTOR_CACHE_DIR', 'torchinductor'),
            ('CUDA_CACHE_PATH', 'cuda'), ('FLASHINFER_WORKSPACE_BASE', 'flashinfer'),
            ('TORCH_EXTENSIONS_DIR', 'torch_extensions'), ('TORCH_KERNEL_CACHE_PATH', 'torch_kernels')]:
        env[key] = str(cache / directory)
    executable = path(config['executable'], workspace=workspace)
    env['PATH'] = str(executable.parent) + os.pathsep + env.get('PATH', '')
    command = [str(executable), 'serve', str(path(config['model'], workspace=workspace)), '--config', str(output / 'server.yaml'),
               '--device-ids', str(gpu), '--port', str(port), *map(str, config.get('args', []))]
    return spawn(command, workspace, output / 'server.log', env)


def stop(process):
    if process is not None and process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def wait_for_server(process, readiness):
    deadline = time.monotonic() + readiness.get('timeout', 120)
    while True:
        if process.poll() is not None:
            raise RuntimeError('model server exited; see server.log')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('model server readiness deadline')
        try:
            with urlopen(readiness['url'], timeout=min(5, remaining)) as response:
                expected = readiness.get('model')
                if expected is None or any(item['id'] == expected for item in json.load(response)['data']):
                    return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(min(1, remaining))


@contextmanager
def model_service(config, output, native, *, workspace):
    if not config:
        yield
        return
    readiness = config.get('readiness')
    if legacy_server(config):
        if readiness is None:
            endpoint = native['model']['model_kwargs']['api_base'].rstrip('/') + '/models'
            expected = yaml.safe_load((output / 'server.yaml').read_text())['served-model-name']
            readiness = dict(url=endpoint, model=expected, timeout=config['startup_timeout'])
        process = start_server(config, output, workspace=workspace)
    else:
        env = os.environ | config.get('env', {})
        command = [str(part).replace('{run}', str(output)) for part in config['command']]
        process = spawn(command, workspace, output / 'server.log', env)
    try:
        if readiness:
            wait_for_server(process, readiness)
        yield
    finally:
        stop(process)


def run_process(command, cwd, log_path, env):
    process = spawn(command, cwd, log_path, env)
    try:
        if code := process.wait():
            raise RuntimeError(f'{log_path.stem} exited {code}; see {log_path}')
    finally:
        stop(process)


def solve(config, output, *, workspace):
    env = os.environ | {'PYTHONUNBUFFERED': '1'}
    if legacy_server(config.get('server')):
        env.update(OPENAI_API_KEY='EMPTY', HF_HUB_OFFLINE='1', HF_DATASETS_OFFLINE='1')
    env.update(config.get('batch_env', {}))
    source = output / 'frozen/src'
    if (source / 'minisweagent').is_dir():
        env['PYTHONPATH'] = os.pathsep.join(p for p in (str(source), env.get('PYTHONPATH')) if p)
    command = [sys.executable, '-m', 'minisweagent.run.benchmarks.swebench', '--subset', str(output / 'data'),
               '--split', 'test', '--workers', str(config.get('workers', 1)), '-c', str(output / 'agent.yaml'),
               '-o', str(output / 'run')]
    run_process(command, workspace, output / 'batch.log', env)
    if not predictions_complete(output):
        raise RuntimeError('batch ended with missing predictions; inspect exit statuses before resuming')


def predictions_complete(output):
    predictions = output / 'run/preds.json'
    return predictions.is_file() and read(predictions).keys() == {
        row['instance_id'] for row in read(output / 'tasks.json')}


def grade(config, output, *, workspace):
    evaluation = output / 'evaluation'
    evaluation.mkdir(exist_ok=True)
    dataset = config.get('dataset') or str(path(config['dataset_name'], output, workspace=workspace))
    if revision := config.get('revision'):
        from datasets import load_dataset

        task_ids = {row['instance_id'] for row in read(output / 'tasks.json')}
        rows = load_dataset(config['dataset'], split=config.get('split', 'test'), revision=revision)
        selected = [row for row in rows if row['instance_id'] in task_ids]
        if {row['instance_id'] for row in selected} != task_ids:
            raise ValueError('the pinned grading dataset is missing selected tasks')
        grading_input = evaluation / 'tasks.json'
        grading_input.write_text(json.dumps(selected))
        dataset = str(grading_input)
    command = [sys.executable, '-m', 'swebench.harness.run_evaluation',
               '--dataset_name', dataset,
               '--predictions_path', str(output / 'run/preds.json'), '--run_id', config.get('run_id', output.name),
               *map(str, config.get('args', ()))]
    env = os.environ | {'PYTHONUNBUFFERED': '1'} | config.get('env', {})
    run_process(command, evaluation, evaluation / 'grading.log', env)


def report(config, *, workspace):
    destination = path(config['output'], workspace=workspace)
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(ROOT / 'scripts/qat_sev_report.py'),
               '--success-config', str(path(config['success_config'], workspace=workspace)),
               '--output', str(destination), '--run-root', str(workspace)]
    for option in ('model_name', 'tokenizer'):
        if value := config.get(option):
            value = path(value, workspace=workspace) if option == 'tokenizer' else value
            command += ['--' + option.replace('_', '-'), str(value)]
    subprocess.run(command, cwd=workspace, check=True)


def report_is_current(output):
    summary = output / 'results.json'
    if not summary.is_file() or not (output / 'metrics.csv').is_file():
        return False
    inputs = read(summary)['provenance']['inputs']
    if any(not Path(source).is_file() or sha(source) != digest for source, digest in inputs.items()):
        raise ValueError('report inputs have changed; select a new report output directory')
    return True


@dataclass(frozen=True)
class ExperimentDependencies:
    task_loader: Callable = tasks
    index_provider: Callable = prepare_index
    environment_factory: Callable = get_sb_environment
    model_service: Callable = model_service
    solve: Callable = solve
    grade: Callable = grade
    report: Callable = report


@contextmanager
def container_scope(executable, output):
    try:
        yield
    finally:
        if executable:
            failed = sys.exc_info()[0] is not None
            try:
                owned = subprocess.check_output([executable, 'ps', '-aq', '--filter',
                    f'label=aci.experiment={output}'], text=True, timeout=60).split()
                if owned:
                    subprocess.run([executable, 'rm', '-f', *owned], check=True,
                                   stdout=subprocess.DEVNULL, timeout=60)
            except (OSError, subprocess.SubprocessError):
                if not failed:
                    raise
                logging.getLogger(__name__).exception('Could not clean up containers for %s', output)


def run_one(config, *, workspace, dependencies, resume=False, prepare_only=False):
    output = path(config['output'], workspace=workspace)
    output.mkdir(parents=True, exist_ok=True)
    with locked(output / '.lock', nonblocking=True):
        rows, native = prepare(config, output, resume, workspace=workspace,
                               task_loader=dependencies.task_loader, index_provider=dependencies.index_provider)
        print(f'Prepared {len(rows)} full-solve tasks in {output}', flush=True)
        server = config.get('server')
        preflight = config.get('preflight', legacy_server(server))
        if preflight is True:
            preflight = {}
        checked = isinstance(preflight, dict)
        if (checked or not prepare_only) and not (resume and predictions_complete(output)):
            with container_scope(docker_executable(native), output):
                if checked:
                    def check(row):
                        check_environment(dependencies.environment_factory(native, row),
                                          preflight.get('command', 'git status --porcelain'),
                                          require_empty=preflight.get('require_empty', True))
                    with ThreadPoolExecutor(max_workers=config.get('preparation_workers', 1)) as pool:
                        list(pool.map(check, rows))
                if not prepare_only:
                    with dependencies.model_service(server, output, native, workspace=workspace):
                        dependencies.solve(config, output, workspace=workspace)
        completion = output / 'evaluation/.complete'
        if not prepare_only and config.get('grading') and not (resume and completion.is_file()):
            dependencies.grade(config['grading'], output, workspace=workspace)
            completion.parent.mkdir(exist_ok=True)
            completion.touch()
    return output


def configured_runs(config, workspace):
    options = {key: value for key, value in config.items() if key not in ('runs', 'report', 'workspace')}
    if workspace != ROOT:
        options['workspace'] = str(workspace)
    runs = [recursive_merge(options, variant) for variant in config.get('runs', [{}])]
    outputs = {path(run['output'], workspace=workspace) for run in runs}
    if not outputs or len(outputs) != len(runs):
        raise ValueError('runs require distinct output paths')
    return runs


def run_pipeline(config, *, workspace=ROOT, dependencies=None, resume=False, prepare_only=False, config_file=None):
    workspace = Path(workspace).resolve()
    dependencies = dependencies or ExperimentDependencies()
    runs = configured_runs(config, workspace)
    report_settings = dict(config.get('report') or {})
    if report_settings and 'success' in report_settings and 'success_config' not in report_settings:
        if config_file is None:
            raise ValueError('inline success settings require the source experiment file')
        report_settings['success_config'] = str(config_file.resolve())
    outputs = [run_one(run, workspace=workspace, dependencies=dependencies,
                       resume=resume, prepare_only=prepare_only) for run in runs]
    if prepare_only or not report_settings:
        return
    report_dir = path(report_settings['output'], workspace=workspace)
    if resume and report_is_current(report_dir):
        return
    if not report_settings.get('model_name'):
        predictions = read(outputs[0] / 'run/preds.json')
        report_settings['model_name'] = next(iter(predictions.values()))['model_name_or_path']
    dependencies.report(report_settings, workspace=workspace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    logging.getLogger('minisweagent.environment').setLevel(logging.INFO)
    config = load_experiment(args.config)
    workspace = path(config['workspace'], workspace=args.config.resolve().parent) if 'workspace' in config else ROOT
    run_pipeline(config, workspace=workspace, resume=args.resume, prepare_only=args.prepare_only,
                 config_file=args.config)


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt(f'signal {signum}')
    signal.signal(signal.SIGTERM, interrupted)
    main()
