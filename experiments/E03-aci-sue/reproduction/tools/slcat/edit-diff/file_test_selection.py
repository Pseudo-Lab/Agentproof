"""Compare direct imports and measured execution at the same file granularity.

Every test file runs in a fresh process, during both preparation and checking.
Coverage owns tracing; there are no test-context, fixture, or cache-clear hooks.
The caller supplies the same public test-file list to both selectors.
"""
import argparse
import ast
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

import impact_tests as impact
import related_tests as native


def imports(path):
    """Syntactic imports, aliases, and explicitly qualified module references."""
    tree = ast.parse(Path(path).read_bytes(), filename=path)
    module = native.module_of(path)[1]
    package = module if Path(path).name == '__init__.py' else module.rpartition('.')[0]
    bindings, imported = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            origin = importlib.util.resolve_name('.' * node.level + (node.module or ''), package)
            for alias in node.names:
                if alias.name != '*':
                    name = origin + '.' + alias.name
                    bindings[alias.asname or alias.name] = name
                    imported.add(name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bindings[alias.asname or alias.name.split('.')[0]] = alias.name if alias.asname else alias.name.split('.')[0]
    for node in ast.walk(tree):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if parts and isinstance(node, ast.Name) and node.id in bindings:
            imported.add('.'.join([bindings[node.id], *reversed(parts)]))
    return imported


def execute(test_file, runner, timeout, measure=False):
    """One file, one native subprocess; no process is reused for another file."""
    argv = native.command([test_file], runner=runner)
    with tempfile.TemporaryDirectory(prefix='aci-file-coverage-') as temporary:
        env = dict(os.environ, COVERAGE_FILE=str(Path(temporary) / '.coverage'))
        report = Path(temporary) / 'units.json'
        if runner == 'pytest':
            argv = native.units_module().command(argv, report)
        if measure:
            argv = [argv[0], '-m', 'coverage', 'run', '--rcfile=/dev/null', '--source=.', *argv[1:]]
        # GNU timeout also terminates descendants of an interrupted native run.
        result = native.run_tests(['timeout', '--signal=KILL', str(timeout), *argv], '.', env, timeout + 1)
        if report.is_file():
            units = json.loads(report.read_text())
            result['diagnostics'] = {
                node: native.failure_report({'test_units': units}, node)
                for node, case in units.get('case_reports', {}).items()
                if any(r['outcome'] == 'failed' for r in case['reports'])}
        lines = {}
        if measure and result['completed']:
            output = Path(temporary) / 'coverage.json'
            exported = native.run_tests([argv[0], '-m', 'coverage', 'json', '--rcfile=/dev/null',
                                         '-o', str(output)], '.', env, timeout)
            if exported['returncode'] != 0 or not output.is_file():
                raise ValueError('coverage export unavailable: ' + exported['log_tail'])
            lines = {str(Path(p)): item['executed_lines']
                     for p, item in json.loads(output.read_text())['files'].items()}
        elif measure:
            raise ValueError(f"{test_file}: preparation incomplete ({result['outcome']}): {result['log_tail']}")
        return result, lines


def run_files(test_files, runner, timeout, workers=1, measure=False, on_event=None):
    """A bounded queue of fresh native processes, with immediate completion events."""
    if workers < 1:
        raise ValueError('workers must be positive')
    files = list(dict.fromkeys(test_files))
    start = time.monotonic()
    results, events = {}, []
    event_lock = Lock()

    def emit(kind, path, **fields):
        with event_lock:
            event = dict(event=kind, file=path, seconds=time.monotonic() - start, **fields)
            events.append(event)
            if on_event:
                on_event(event)

    def work(path):
        emit('started', path)
        result, lines = execute(path, runner, timeout, measure)
        emit('finished', path, outcome=result['outcome'],
             counts=dict(Counter(result.get('status', {}).values())),
             failures=result.get('diagnostics', {}))
        return result, lines

    with ThreadPoolExecutor(max_workers=min(workers, len(files)) or 1) as pool:
        pending = {pool.submit(work, path): path for path in files}
        for future in as_completed(pending):
            results[pending[future]] = future.result()
    finished = [e['seconds'] for e in events if e['event'] == 'finished']
    failed = [e['seconds'] for e in events if e.get('outcome') == 'failed']
    return dict(results={path: results[path] for path in files}, events=events,
                workers=workers, wall_seconds=time.monotonic() - start,
                first_result_seconds=min(finished) if finished else None,
                first_failure_seconds=min(failed) if failed else None)


def prepare(test_files, timeout, workers=1, on_event=None):
    if native.git('diff', '--name-only', 'HEAD').strip() or native.git('ls-files', '--others', '--exclude-standard', '*.py').strip():
        raise ValueError('prepare on a clean base')
    sources = {p: Path(p).read_bytes() for p in native.git('ls-files', '-z', '*.py').split('\0') if p and Path(p).is_file()}
    if not test_files or any(p not in sources for p in test_files):
        raise ValueError('supply existing tracked Python test files')
    kind = impact.runner()
    data = dict(schema=1, base=native.git('rev-parse', 'HEAD').strip(), runner=kind,
                environment=impact.environment(kind), tests=list(dict.fromkeys(test_files)),
                blocks={p: impact.blocks(raw, p) for p, raw in sources.items()},
                hashes={p: impact.digest(raw) for p, raw in sources.items()},
                modules={p: native.module_of(p)[1] for p in sources},
                imports={p: sorted(imports(p)) for p in test_files}, dependencies={}, baseline={})
    impact.clear_bytecode(sources)
    run = run_files(data['tests'], kind, timeout, workers, measure=True, on_event=on_event)
    data['preparation'] = {key: value for key, value in run.items() if key != 'results'}
    for test_file, (result, lines) in run['results'].items():
        data['baseline'][test_file] = result
        data['dependencies'][test_file] = {
            path: [name for name, block in data['blocks'][path].items()
                   if any(block['start'] <= line <= block['end'] for line in executed)]
            for path, executed in lines.items() if path in data['blocks']}
    if any(not Path(p).is_file() or impact.digest(Path(p).read_bytes()) != sha for p, sha in data['hashes'].items()):
        raise ValueError('source changed during preparation')
    return data


def select(data):
    if data['schema'] != 1 or data['base'] != native.git('rev-parse', 'HEAD').strip():
        raise ValueError('index/base mismatch')
    if data['environment'] != impact.environment(data['runner']):
        raise ValueError('index/runtime mismatch')
    changed, unknown = {}, []
    for path in impact.changed_paths():
        if path not in data['blocks']:
            unknown.append(path)
            continue
        raw = Path(path).read_bytes() if Path(path).is_file() else b''
        after = impact.blocks(raw, path)
        before = data['blocks'][path]
        changed[path] = {name for name in before.keys() | after.keys()
                         if before.get(name, {}).get('sha256') != after.get(name, {}).get('sha256')}
        if not changed[path] and impact.digest(raw) != data['hashes'][path]:
            changed[path] = set(before)  # Source text itself can be inspected.
    targets = set()
    for path, names in changed.items():
        for name in names:
            symbol = name.split('#', 1)[0]
            parents = symbol.split('.')
            targets.update(data['modules'][path] + '.' + '.'.join(parents[:n])
                           for n in range(1, len(parents) + 1) if symbol != '<module>')
    direct, execution = [], []
    for test_file in data['tests']:
        if test_file in changed or targets.intersection(data['imports'][test_file]):
            direct.append(test_file)
        if test_file in changed or any(names.intersection(data['dependencies'][test_file].get(path, []))
                                       for path, names in changed.items()):
            execution.append(test_file)
    return dict(direct_import=direct, execution=execution, unindexed_changes=unknown)


def compare(data, timeout, workers=1, on_event=None):
    started = time.monotonic()
    selected = select(data)
    selection_seconds = time.monotonic() - started
    impact.clear_bytecode(impact.changed_paths())
    runs = {}
    # Arms run separately so they compete for the same CPU budget, not with each other.
    for arm in ('direct_import', 'execution'):
        report = (lambda event, arm=arm: on_event(dict(event, arm=arm))) if on_event else None
        runs[arm] = run_files(selected[arm], data['runner'], timeout, workers, on_event=report)
    return dict(selection=selected, selection_seconds=selection_seconds,
                results={arm: {p: item[0] for p, item in run['results'].items()} for arm, run in runs.items()},
                timing={arm: {k: v for k, v in run.items() if k != 'results'} for arm, run in runs.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'select', 'compare'))
    parser.add_argument('index', type=Path)
    parser.add_argument('tests', nargs='*')
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--workers', type=int, default=1)
    args = parser.parse_args()
    import sys
    progress = lambda event: print(json.dumps(event), file=sys.stderr, flush=True)
    if args.action == 'prepare':
        if args.index.exists():
            parser.error('index already exists')
        data = prepare(args.tests, args.timeout, args.workers, progress)
        # Exclusive creation preserves previous preparation evidence.
        with args.index.open('x') as stream:
            json.dump(data, stream)
        print(f"Prepared {len(data['tests'])} independent test-file processes")
    else:
        data = json.loads(args.index.read_text())
        print(json.dumps(select(data) if args.action == 'select' else compare(data, args.timeout, args.workers, progress)))


if __name__ == '__main__':
    main()
