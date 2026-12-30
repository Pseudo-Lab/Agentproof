"""Repeated task success; CLI entry point is scripts/qat_sev_report.py only."""
import csv
from collections import Counter
import math
from pathlib import Path
import random
import re
import statistics
import sys

import yaml

from . import command_outcomes as co

POLICIES = ('all_final_patches', 'direct_submission')
REFERENCE = 'https://github.com/openai/human-eval/blob/master/human_eval/evaluation.py'
CUSTOM_TOOL_SETS = {
    ('ACI_TOOL_S', 'ACI_S_IMPLEMENTATION', 'sweagent'): ('find_file', 'search_file', 'search_dir'),
    ('ACI_TOOL_U', 'ACI_U_IMPLEMENTATION', 'codestruct'): ('readCode',),
    ('ACI_TOOL_E', 'ACI_E_IMPLEMENTATION', 'codestruct'): ('editCode', 'str_replace', 'create_file'),
    ('ACI_TOOL_E', 'ACI_E_IMPLEMENTATION', 'sweagent_lint'): (
        'open', 'goto', 'scroll_up', 'scroll_down', 'create', 'edit'),
}
FAILURE_TYPES = (
    'argument_or_usage',
    'shell_quoting_or_syntax',
    'target_not_found_or_ambiguous',
    'syntax_or_lint_rejection',
    'path_or_file_error',
    'other_error',
)
_CLAUSE_CMD_RE = re.compile(r"(?:^|[;&|\n])\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*([^\s;&|\n'\"]+)")
_BASH_SYNTAX_RE = re.compile(
    r"^bash: -c: line \d+: (?:unexpected EOF while looking for matching|syntax error near unexpected token)")
_BASH_DELIM_RE = re.compile(r"^bash: line \d+: (?:end_of_edit|EOF): command not found$")
_EDITCODE_OK_RE = re.compile(
    r"^✅ Successfully executed (?:replace_node|insert_node|delete_node|replace_in_node) on '")
_CREATE_OK_RE = re.compile(r"^Success: (?:Created|Overwritten) ")
_OPEN_LINE_RE = re.compile(r"^Error: File .+:\d+ not found$")
_OPEN_FLAG_RE = re.compile(r"^Error: File -")
_OPEN_PATH_RE = re.compile(r"^Error: File .+ not found$")
_STR_DUP_RE = re.compile(r"^Error: String appears \d+ times in file")
_DIR_MISSING_RE = re.compile(r"^Directory .+ not found$")
_CREATE_EXISTS_RE = re.compile(r"^Warning: File '.+' already exists\.$")
_ARGPARSE_ERR_RE = re.compile(r"^(?:[^\s]*/)?([A-Za-z_][A-Za-z0-9_]*): error: ")
_ARGPARSE_USAGE_RE = re.compile(r"^usage: ([A-Za-z_][A-Za-z0-9_]*)\b")
_TOO_MANY_RE = re.compile(r"^More than \d+ files matched\b")


def load_tokenizer(evaluator, model_family, inputs, *, model_name=None, tokenizer_path=None):
    expected_model = model_name or evaluator.MODEL_NAMES[model_family]
    token_path = (Path(tokenizer_path) if tokenizer_path is not None else
                  evaluator.ROOT / 'models' / expected_model.split('/')[-1] / 'tokenizer.json')
    if tokenizer_path is None and not token_path.is_file():
        return None
    from tokenizers import Tokenizer
    inputs[str(token_path.resolve())] = evaluator.sha(token_path)
    return Tokenizer.from_file(str(token_path))


def prompt_breakdown(data, costs, responses, tokenizer):
    billed = [r['prompt_tokens'] for r in responses if r.get('prompt_tokens') is not None]
    first_call = billed[0] if billed else None
    prompt_tokens = costs.get('prompt_tokens')
    billed_calls = len(billed) if billed and prompt_tokens is not None else None
    msgs = data.get('messages', [])
    sys_tokens = None
    if tokenizer is not None and msgs and msgs[0].get('role') == 'system':
        content = msgs[0].get('content')
        if isinstance(content, str):
            sys_tokens = len(tokenizer.encode(content, add_special_tokens=False).ids)
    sys_cum = sys_tokens * billed_calls if sys_tokens is not None and billed_calls is not None else None
    dynamic = prompt_tokens - sys_cum if prompt_tokens is not None and sys_cum is not None else None
    return {
        'prompt.billed_responses': billed_calls,
        'prompt.first_call_tokens': first_call,
        'prompt.system_tokens': sys_tokens,
        'prompt.system_tokens_cumulative': sys_cum,
        'prompt.dynamic_tokens': dynamic,
    }


def enabled_custom_tools(data):
    env = data.get('info', {}).get('config', {}).get('environment', {}).get('env', {})
    enabled = set()
    for (flag, impl_key, impl_val), tools in CUSTOM_TOOL_SETS.items():
        if str(env.get(flag)) == '1' and env.get(impl_key) == impl_val:
            enabled.update(tools)
    return enabled


def _tool_failure_hits(invoked_set, lines):
    """Match pinned custom-tool stdout/stderr lines; never scan source previews."""
    hits = []  # list of (tool, category, detail)
    for line in lines:
        m = _ARGPARSE_ERR_RE.match(line)
        if m and m[1] in invoked_set:
            hits.append((m[1], 'argument_or_usage', 'argparse_error'))
            continue
        m = _ARGPARSE_USAGE_RE.match(line)
        if m and m[1] in invoked_set:
            hits.append((m[1], 'argument_or_usage', 'argparse_usage'))
            continue
        if 'editCode' in invoked_set:
            if line.startswith('❌ Error: Operation would create syntax errors:'):
                hits.append(('editCode', 'syntax_or_lint_rejection', 'new_syntax_error'))
            elif line.startswith('❌ Error: Original file has syntax errors:'):
                hits.append(('editCode', 'syntax_or_lint_rejection', 'original_file_syntax_error'))
            elif line.startswith('❌ Error: --replacement required'):
                hits.append(('editCode', 'argument_or_usage', 'missing_replacement_flag'))
            elif line.startswith('❌ Error: ❌ Selector ') or line.startswith('❌ Error: ❌ AMBIGUOUS SELECTOR:'):
                detail = 'ambiguous_selector' if 'AMBIGUOUS SELECTOR' in line else 'selector_not_found'
                hits.append(('editCode', 'target_not_found_or_ambiguous', detail))
            elif line.startswith('❌ Error: Unsupported language:') or line.startswith(('❌ Error: File not found:', '❌ Error: Path not found:')):
                detail = 'unsupported_language' if 'Unsupported language' in line else 'path_not_found'
                hits.append(('editCode', 'path_or_file_error', detail))
            elif line.startswith('❌ Error: '):
                hits.append(('editCode', 'other_error', 'editcode_error'))
        if 'str_replace' in invoked_set:
            if line == 'Error: String not found in file':
                hits.append(('str_replace', 'target_not_found_or_ambiguous', 'string_not_found'))
            elif _STR_DUP_RE.match(line):
                hits.append(('str_replace', 'target_not_found_or_ambiguous', 'string_not_unique'))
            elif line.startswith('Error: File not found:'):
                hits.append(('str_replace', 'path_or_file_error', 'path_not_found'))
        if 'create_file' in invoked_set:
            if line.startswith(('Error: File already exists', 'Error: Path not found:', 'Error: File not found:')):
                hits.append(('create_file', 'path_or_file_error', 'file_or_path_error'))
            elif line.startswith('Error: ') and 'str_replace' not in invoked_set and 'readCode' not in invoked_set:
                hits.append(('create_file', 'other_error', 'create_file_error'))
        if 'readCode' in invoked_set:
            if line.startswith(('Error: Path not found: ', 'Error: Could not read ')):
                hits.append(('readCode', 'path_or_file_error', 'path_not_found'))
        if 'edit' in invoked_set:
            if line.startswith('Your proposed edit has introduced new syntax error(s).'):
                hits.append(('edit', 'syntax_or_lint_rejection', 'lint_or_syntax_error'))
            elif line == 'Usage: edit <start_line>:<end_line>':
                hits.append(('edit', 'argument_or_usage', 'edit_usage'))
            elif line == 'No file opened. Use the `open` command first.':
                hits.append(('edit', 'path_or_file_error', 'no_file_opened'))
        if 'open' in invoked_set:
            if line.startswith('Usage: open '):
                hits.append(('open', 'argument_or_usage', 'open_usage'))
            elif _OPEN_FLAG_RE.match(line):
                hits.append(('open', 'argument_or_usage', 'open_flag_misuse'))
            elif _OPEN_LINE_RE.match(line):
                hits.append(('open', 'argument_or_usage', 'open_path_colon_line'))
            elif _OPEN_PATH_RE.match(line):
                hits.append(('open', 'path_or_file_error', 'path_not_found'))
        if 'create' in invoked_set and _CREATE_EXISTS_RE.match(line):
            hits.append(('create', 'path_or_file_error', 'file_already_exists'))
        search_tools = invoked_set & {'search_dir', 'search_file', 'find_file'}
        if search_tools:
            if _DIR_MISSING_RE.match(line):
                hits.append((sorted(search_tools)[0], 'path_or_file_error', 'directory_not_found'))
            elif any(line.startswith(f'Usage: {t}') for t in search_tools):
                tool = next(t for t in sorted(search_tools) if line.startswith(f'Usage: {t}'))
                hits.append((tool, 'argument_or_usage', 'search_usage'))
    return hits


def _has_success_receipt(invoked_set, lines):
    for line in lines:
        if 'editCode' in invoked_set and (_EDITCODE_OK_RE.match(line) or line == '✅ String replacement completed successfully'):
            return True
        if 'str_replace' in invoked_set and line.startswith('Success: Replaced text in '):
            return True
        if 'create_file' in invoked_set and _CREATE_OK_RE.match(line):
            return True
        if 'edit' in invoked_set and line == 'File updated. Please review the changes and make sure they are correct':
            return True
        if 'open' in invoked_set and line.startswith('[File: '):
            return True
        if 'readCode' in invoked_set and line.startswith((
                'Lines ', 'Found ', 'Signatures in ', 'Full content of ', 'Note: Requested end line ')):
            return True
    return False


def measure_custom_tools(data, actions):
    enabled = enabled_custom_tools(data)
    summary = dict(
        enabled=sorted(enabled),
        total_actions=len(actions),
        custom_actions=0,
        failed_actions=0,
        applied_with_shell_error=0,
        applied_with_shell_error_details=Counter(),
        empty_search_or_lookup=0,
        too_many_search_matches=0,
        failure_types=Counter({k: 0 for k in FAILURE_TYPES}),
        failure_details=Counter(),
        tools={t: dict(actions=0, failures=0, applied_with_shell_error=0,
                       empty_search_or_lookup=0,
                       failure_types=Counter({k: 0 for k in FAILURE_TYPES}))
               for t in sorted(enabled)},
    )
    if not enabled:
        return summary
    for action in actions:
        cmd = action.get('command') or ''
        names, _, parse_reason = co.commands(cmd)
        if names:
            invoked = [n for n in names if n in enabled]
        elif parse_reason is not None:
            invoked = [Path(m).name for m in _CLAUSE_CMD_RE.findall(cmd) if Path(m).name in enabled]
        else:
            invoked = []
        if not invoked:
            continue
        uniq = sorted(set(invoked))
        invoked_set = set(uniq)
        primary_tool = invoked[0]
        summary['custom_actions'] += 1
        for tool in uniq:
            summary['tools'][tool]['actions'] += 1
        if action.get('observation_status') != 'observed':
            continue
        oi = action.get('observation_message_index')
        raw = data['messages'][oi].get('extra', {}).get('raw_output') if oi is not None else None
        if not isinstance(raw, str):
            continue
        rc = action.get('returncode')
        lines = [ln.strip() for ln in co.receipt_output(raw).splitlines() if ln.strip()]
        hits = _tool_failure_hits(invoked_set, lines)
        has_bash_syntax = any(_BASH_SYNTAX_RE.match(ln) for ln in lines)
        has_bash_delim = any(_BASH_DELIM_RE.match(ln) for ln in lines)
        has_ok = _has_success_receipt(invoked_set, lines)
        if hits:
            summary['failed_actions'] += 1
            _, top_cat, top_detail = hits[0]
            summary['failure_types'][top_cat] += 1
            summary['failure_details'][f'{top_cat}:{top_detail}'] += 1
            seen_tools = set()
            for tool, cat, _ in hits:
                if tool not in seen_tools:
                    seen_tools.add(tool)
                    summary['tools'][tool]['failures'] += 1
                    summary['tools'][tool]['failure_types'][cat] += 1
        elif has_bash_syntax and not has_ok:
            detail = 'markup_token_leak' if '<|"|>' in cmd else 'bash_quoting_or_syntax'
            summary['failed_actions'] += 1
            summary['failure_types']['shell_quoting_or_syntax'] += 1
            summary['failure_details'][f'shell_quoting_or_syntax:{detail}'] += 1
            summary['tools'][primary_tool]['failures'] += 1
            summary['tools'][primary_tool]['failure_types']['shell_quoting_or_syntax'] += 1
        elif has_ok and rc not in (0, None):
            if has_bash_delim and 'edit' in invoked_set:
                detail = 'malformed_delimiter_after_edit'
                target_tool = 'edit'
            elif has_bash_syntax and 'editCode' in invoked_set:
                detail = 'quote_breakout_after_editCode'
                target_tool = 'editCode'
            elif '<|"|>' in cmd:
                detail = 'markup_token_leak_after_output'
                target_tool = primary_tool
            else:
                detail = None
                target_tool = None
            if detail is not None:
                summary['applied_with_shell_error'] += 1
                summary['applied_with_shell_error_details'][detail] += 1
                summary['tools'][target_tool]['applied_with_shell_error'] += 1
        else:
            # Separate benign zero-match lookups/searches; never count as tool failures.
            if 'readCode' in invoked_set and any(ln.startswith(('No match for ', 'No matches for ')) for ln in lines):
                summary['empty_search_or_lookup'] += 1
                summary['tools']['readCode']['empty_search_or_lookup'] += 1
            search_tools = sorted(invoked_set & {'find_file', 'search_file', 'search_dir'})
            if search_tools and any(ln.startswith('No matches found') for ln in lines):
                summary['empty_search_or_lookup'] += 1
                summary['tools'][search_tools[0]]['empty_search_or_lookup'] += 1
            if search_tools and any(_TOO_MANY_RE.match(ln) for ln in lines):
                summary['too_many_search_matches'] += 1
    if sum(summary['failure_types'].values()) != summary['failed_actions']:
        raise ValueError('custom tool failure accounting mismatch')
    return summary


def merge_custom_tools(items):
    enabled = sorted({t for item in items for t in item['enabled']})
    total_actions = sum(item['total_actions'] for item in items)
    custom_actions = sum(item['custom_actions'] for item in items)
    failed_actions = sum(item['failed_actions'] for item in items)
    applied_err = sum(item['applied_with_shell_error'] for item in items)
    ft = {k: sum(item['failure_types'][k] for item in items) for k in FAILURE_TYPES}
    if sum(ft.values()) != failed_actions:
        raise ValueError('merged custom tool failure accounting mismatch')
    details = Counter()
    applied_details = Counter()
    for item in items:
        details.update(item['failure_details'])
        applied_details.update(item['applied_with_shell_error_details'])
    tools = {}
    for t in enabled:
        t_actions = sum(item['tools'][t]['actions'] for item in items if t in item['tools'])
        t_fail = sum(item['tools'][t]['failures'] for item in items if t in item['tools'])
        t_app = sum(item['tools'][t]['applied_with_shell_error'] for item in items if t in item['tools'])
        t_empty = sum(item['tools'][t]['empty_search_or_lookup'] for item in items if t in item['tools'])
        t_ft = {k: sum(item['tools'][t]['failure_types'][k] for item in items if t in item['tools'])
                for k in FAILURE_TYPES}
        tools[t] = dict(
            actions=t_actions,
            failures=t_fail,
            failure_rate=(t_fail / t_actions) if t_actions else None,
            applied_with_shell_error=t_app,
            empty_search_or_lookup=t_empty,
            failure_types=t_ft,
        )
    return dict(
        enabled=enabled,
        total_actions=total_actions,
        custom_actions=custom_actions,
        usage_share=(custom_actions / total_actions) if total_actions else None,
        failed_actions=failed_actions,
        failure_rate=(failed_actions / custom_actions) if custom_actions else None,
        applied_with_shell_error=applied_err,
        applied_with_shell_error_details=dict(sorted(applied_details.items())),
        empty_search_or_lookup=sum(item['empty_search_or_lookup'] for item in items),
        too_many_search_matches=sum(item['too_many_search_matches'] for item in items),
        failure_types=ft,
        failure_details=dict(sorted(details.items())),
        tools=tools,
    )


def pass_at_k(n, correct, k):
    if not 1 <= k <= n or not 0 <= correct <= n:
        raise ValueError('pass@k requires 1 <= k <= n and 0 <= correct <= n')
    return 1 - math.comb(n - correct, k) / math.comb(n, k)


def interval(values, k):
    """Sharp bounds over unknown verdicts; never silently replace missing grades."""
    known_successes = sum(v == 1 for v in values)
    missing = values.count(None)
    return (pass_at_k(len(values), known_successes, k),
            pass_at_k(len(values), known_successes + missing, k))


def aggregate(matrix, ks):
    if not matrix or len({len(v) for v in matrix.values()}) != 1:
        raise ValueError('nonempty task matrix with a fixed repetition count required')
    complete = {iid: v for iid, v in matrix.items() if None not in v}
    metrics = {}
    for k in ks:
        bounds = [interval(v, k) for v in matrix.values()]
        low, high = (statistics.fmean(b[i] for b in bounds) for i in (0, 1))
        metrics[f'pass@{k}'] = dict(value=low if low == high else None, lower=low, upper=high,
            complete_task_mean=statistics.fmean(pass_at_k(len(v), sum(v), k) for v in complete.values())
            if complete else None)
    metrics['success_rate'] = dict(metrics['pass@1'])
    repeats = list(zip(*matrix.values()))
    per_run = [dict(seed_index=i, successes=sum(x == 1 for x in v), missing=v.count(None),
                    success_rate=None if None in v else statistics.fmean(v)) for i, v in enumerate(repeats)]
    rates = [run['success_rate'] for run in per_run]
    run_means = [statistics.fmean(v) for v in zip(*complete.values())] if complete else []
    complete_sd = statistics.stdev(run_means) if len(run_means) > 1 else None
    metrics['success_rate'].update(
        sd=statistics.stdev(rates) if len(rates) > 1 and None not in rates else None,
        complete_task_sd=complete_sd)
    return dict(tasks=len(matrix), repetitions=len(repeats), complete_tasks=len(complete),
                success_count_histogram={str(c): sum(sum(v) == c for v in complete.values())
                                         for c in range(len(repeats) + 1)},
                incomplete_task_ids=sorted(matrix.keys() - complete.keys()),
                missing_verdicts=sum(v.count(None) for v in matrix.values()),
                confirmed_successes=sum(x == 1 for v in matrix.values() for x in v),
                metrics=metrics, per_run=per_run,
                complete_task_run_rates=run_means,
                complete_task_run_sd=complete_sd)


def paired_comparison(left, right, ks, samples, seed):
    """Resample paired tasks, keeping all repeats of a task together."""
    if left.keys() != right.keys():
        raise ValueError('paired comparison requires identical assigned tasks')
    ids = sorted(iid for iid in left if None not in left[iid] and None not in right[iid])
    result = dict(assigned_tasks=len(left), paired_complete_tasks=len(ids),
                  excluded_task_ids=sorted(left.keys() - set(ids)), metrics={})
    result['task_groups'] = {label: [] for label in ('left_only', 'right_only', 'both', 'neither')}
    for iid in ids:
        a, b = any(left[iid]), any(right[iid])
        label = 'both' if a and b else 'left_only' if a else 'right_only' if b else 'neither'
        result['task_groups'][label].append(iid)
    for k in ks:
        bounds = [(interval(left[iid], k), interval(right[iid], k)) for iid in left]
        full_bounds = [statistics.fmean(a[0] - b[1] for a, b in bounds),
                       statistics.fmean(a[1] - b[0] for a, b in bounds)]
        differences = [pass_at_k(len(left[iid]), sum(left[iid]), k)
                       - pass_at_k(len(right[iid]), sum(right[iid]), k) for iid in ids]
        if not differences:
            result['metrics'][f'pass@{k}'] = dict(delta=None, ci95=None, full_cohort_delta_bounds=full_bounds)
            continue
        rng = random.Random(seed)
        boot = sorted(statistics.fmean(rng.choices(differences, k=len(ids))) for _ in range(samples))
        lo, hi = boot[int(.025 * (samples - 1))], boot[math.ceil(.975 * (samples - 1))]
        result['metrics'][f'pass@{k}'] = dict(delta=statistics.fmean(differences), ci95=[lo, hi],
            full_cohort_delta_bounds=full_bounds, left_better_tasks=sum(d > 1e-12 for d in differences),
            right_better_tasks=sum(d < -1e-12 for d in differences),
            tied_tasks=sum(abs(d) <= 1e-12 for d in differences))
    result['metrics']['success_rate'] = dict(result['metrics']['pass@1'])
    return result


def policy_success(verdict, status, autosubmitted, policy):
    if not status:
        return None
    if policy == 'direct_submission' and (status != 'Submitted' or autosubmitted):
        return 0
    return verdict


def run_diagnostics(evaluator, rows, seed, planned):
    """Existing cost, edit, regression, termination, prompt-token, and custom-tool diagnostics."""
    keys = [k for k in evaluator.COSTS if k != 'observation_tokens'] + [
        'prompt.billed_responses', 'prompt.first_call_tokens', 'prompt.system_tokens',
        'prompt.system_tokens_cumulative', 'prompt.dynamic_tokens',
        'edit.attempts', 'edit.success', 'edit.failure', 'edit.missing',
        'termination.timeout', 'termination.context', 'regression.task_rate']
    return dict(seed=seed, planned=planned, recorded=len(rows),
        exits=dict(Counter(r['exit_status'] for r in rows)),
        final_outcomes=dict(Counter(r['failure_analysis']['outcome'] for r in rows)),
        values={k: evaluator.mean(r['values'].get(k) for r in rows) for k in keys},
        measured={k: sum(r['values'].get(k) is not None for r in rows) for k in keys},
        direct_submission_count=sum(r['exit_status'] == 'Submitted' and not r['autosubmitted'] for r in rows),
        autosubmitted_count=sum(r['autosubmitted'] for r in rows),
        custom_tools=merge_custom_tools([r['custom_tools'] for r in rows]))


def write_report(evaluator, manifest_path, output, model_family, *, model_name=None, tokenizer_path=None, run_root=None):
    """Use the existing exact-patch grade join and save reusable JSON/CSV artifacts."""
    from run_experiment import load_experiment

    manifest_path, output = Path(manifest_path).resolve(), Path(output).resolve()
    # Avoid accidental overwrite of results or unrelated existing directories.
    if output.exists():
        raise FileExistsError(f'output already exists: {output}; choose a new report directory')
    inputs = {}

    def load(path):
        inputs[str(path)] = evaluator.sha(path)
        return yaml.safe_load(path.read_text())

    config = load_experiment(manifest_path, load=load)
    config = (config.get('report') or {}).get('success', config)
    selected_seeds, ks = config.get('seeds'), config['k']
    seeds = ([None] * len(next(iter(config['methods'].values()), ()))
             if selected_seeds is None else selected_seeds)
    if not seeds or (selected_seeds is not None and len(set(seeds)) != len(seeds)) or 1 not in ks or len(set(ks)) != len(ks):
        raise ValueError('unique seeds and k values including 1 are required')
    for k in ks:
        pass_at_k(len(seeds), 0, k)
    bootstrap = config.get('bootstrap', {'samples': 20000, 'seed': 0})
    if bootstrap['samples'] < 1000:
        raise ValueError('at least 1000 bootstrap samples required')
    methods, rows, versions, seen_paths = {}, [], [], set()
    tokenizer = load_tokenizer(evaluator, model_family, inputs, model_name=model_name, tokenizer_path=tokenizer_path)
    cohort, task_identity = None, None
    common_protocol = None
    first_call_map = {}
    per_method_run_calls = {}
    for name, paths in config['methods'].items():
        if len(paths) != len(seeds):
            raise ValueError(f'{name}: one run per expected seed required')
        matrices = {policy: {} for policy in POLICIES}
        diagnostics = []
        method_profile = None
        for run_index, relative in enumerate(paths):
            root = ((run_root or evaluator.ROOT) / relative).resolve()
            if root in seen_paths:
                raise ValueError('reused run directory: ' + str(root))
            seen_paths.add(root)
            if not (root / 'tasks.json').is_file():
                raise ValueError('success manifest requires native run directories: ' + str(root))
            groups, tasks = evaluator.status_inventory(root, inputs)
            identity = evaluator.object_sha(tasks)
            if cohort is None:
                cohort, task_identity = sorted(tasks), identity
            elif sorted(tasks) != cohort or task_identity != identity:
                raise ValueError('methods/repetitions have different task cohorts or task content')
            for policy in POLICIES:
                for iid in cohort:
                    matrices[policy].setdefault(iid, [None] * len(seeds))
            version = evaluator.status_version(root, (), inputs)
            versions.append(dict(method=name, seed=seeds[run_index], path=str(root), version=version))
            saved = yaml.safe_load((root / 'agent.yaml').read_text())
            profile = evaluator.status_settings(saved)
            observed_seed = profile['model'].get('model_kwargs', {}).pop('seed', None)
            if observed_seed != seeds[run_index]:
                raise ValueError('unexpected saved seed: ' + str(root))
            if method_profile is None:
                method_profile = profile
            elif method_profile != profile:
                raise ValueError(f'{name}: settings differ beyond seed/run paths: '
                                 + ', '.join(evaluator.status_differences(method_profile, profile)))
            protocol = dict(model=profile['model'], seconds=profile['agent'].get('wall_time_limit_seconds'),
                            context=version['context'], workers=version['workers'])
            if common_protocol is None:
                common_protocol = protocol
            elif protocol != common_protocol:
                raise ValueError('model, sampling, budget or concurrency differs between methods')
            grade_cache = {}
            run_rows = []
            for (study, arm), records in groups.items():
                for record in records:
                    data = evaluator.read(record['source_path'])
                    evaluator.validate_model_family(data, model_family, model_name=model_name)
                    if data['info']['config']['model'].get('model_kwargs', {}).get('seed') != observed_seed:
                        raise ValueError('trajectory seed differs from saved run config')
                    status = data['info'].get('exit_status')
                    terminal = next((m.get('extra', {}) for m in reversed(data.get('messages', []))
                                     if m.get('role') == 'exit'), {})
                    auto = bool(terminal.get('autosubmitted') or data['info'].get('autosubmitted'))
                    costs, actions, responses = evaluator.process.extract_trial(data, tasks[record['instance_id']]['repo'])
                    values = {k: costs.get(k) for k in evaluator.COSTS}
                    values.update(prompt_breakdown(data, costs, responses, tokenizer))
                    row = dict(record, study=study, arm=arm, exit_status=status,
                               values=values, autosubmitted=auto,
                               custom_tools=measure_custom_tools(data, actions))
                    evaluator.add_command_outcomes(row, data, actions, inputs)
                    if status:
                        evaluator.add_regression_metrics(row, data, inputs, grade_cache)
                    else:
                        row.update(resolution=dict(reason='unfinished'), regression={})
                        row['values']['resolution.rate'] = None
                        row['failure_analysis'] = dict(outcome='unassessable', reason='unfinished')
                    run_rows.append(row)
                    verdict = row['values']['resolution.rate']
                    outcomes = {p: policy_success(verdict, status, auto, p) for p in POLICIES}
                    for policy, value in outcomes.items():
                        matrices[policy][record['instance_id']][run_index] = value
                    rows.append(dict(method=name, seed=observed_seed, instance_id=record['instance_id'],
                        run=str(root), trajectory=record['source_path'], trajectory_sha256=record['source_sha256'],
                        exit_status=status, autosubmitted=auto, outcomes=outcomes,
                        resolution=row['resolution'], values=row['values'],
                        failure_analysis=row['failure_analysis']))
            first_call_map.setdefault(name, {}).update(
                {(run_index, r['instance_id']): r['values']['prompt.first_call_tokens']
                 for r in run_rows if r['values']['prompt.first_call_tokens'] is not None})
            per_method_run_calls.setdefault(name, []).append(
                [r['values']['prompt.billed_responses'] for r in run_rows
                 if r['values']['prompt.billed_responses'] is not None])
            diagnostics.append(run_diagnostics(evaluator, run_rows, observed_seed, len(tasks)))
        ct_runs = [d['custom_tools'] for d in diagnostics]
        ct_summary = dict(
            totals=merge_custom_tools(ct_runs),
            run_means={
                'usage_share': evaluator.repetition_stats(c['usage_share'] for c in ct_runs),
                'failure_rate': evaluator.repetition_stats(c['failure_rate'] for c in ct_runs),
            },
        )
        methods[name] = dict(policies={p: aggregate(matrices[p], ks) for p in POLICIES}, task_outcomes=matrices,
            diagnostics=dict(per_run=diagnostics, means={k: evaluator.repetition_stats(d['values'][k] for d in diagnostics)
                             for k in diagnostics[0]['values']}, custom_tools=ct_summary))
    if 'Base' in methods:
        base_first = first_call_map.get('Base', {})
        base_sys = methods['Base']['diagnostics']['means']['prompt.system_tokens']['mean']
        for name, method in methods.items():
            cur_first = first_call_map.get(name, {})
            common = sorted(set(cur_first) & set(base_first))
            deltas = [cur_first[k] - base_first[k] for k in common]
            first_delta = statistics.fmean(deltas) if deltas else None
            cur_sys = method['diagnostics']['means']['prompt.system_tokens']['mean']
            sys_delta = (cur_sys - base_sys) if (cur_sys is not None and base_sys is not None) else None
            per_call_overhead = first_delta if first_delta is not None else sys_delta
            run_added = ([statistics.fmean(per_call_overhead * c for c in run_c)
                          for run_c in per_method_run_calls.get(name, []) if run_c]
                         if per_call_overhead is not None else [])
            added_stats = evaluator.repetition_stats(run_added) if run_added else evaluator.repetition_stats([])
            mean_pt = method['diagnostics']['means']['prompt_tokens']['mean']
            method['diagnostics']['prompt_overhead_vs_base'] = dict(
                reference='Base',
                paired_first_call_count=len(common),
                first_call_paired_delta=first_delta,
                first_call_paired_delta_unique=sorted(set(deltas)),
                system_tokens_delta=sys_delta,
                cumulative_added_tokens=added_stats,
                share_of_prompt_tokens=(added_stats['mean'] / mean_pt
                                        if added_stats['mean'] is not None and mean_pt else None),
            )
    comparisons = []
    for left, right in config.get('comparisons', []):
        comparisons.append(dict(left=left, right=right, policies={p: paired_comparison(
            methods[left]['task_outcomes'][p], methods[right]['task_outcomes'][p], ks,
            bootstrap['samples'], bootstrap['seed']) for p in POLICIES}))
    for path in [Path(evaluator.__file__), Path(__file__), Path(evaluator.process.__file__), *evaluator.command_sources()]:
        inputs[str(path.resolve())] = evaluator.sha(path)
    changed = [p for p, digest in inputs.items() if evaluator.sha(p) != digest]
    if changed:
        raise ValueError('inputs changed while evaluating: ' + ', '.join(changed))
    result = dict(schema='repeated_success_v3', primary_metric='success_rate', seeds=seeds, k=ks, protocol=common_protocol,
        definitions=dict(success_rate='mean task success within each run, then mean across runs; equals pass@1',
            success_rate_sd='sample standard deviation (R-1 denominator) across run success rates; null if any run rate is unknown or R < 2; not standard error or confidence interval',
            complete_task_sd='sample standard deviation across run rates restricted to the same tasks graded in every repetition; conditional estimate, not the full assigned cohort',
            pass_at_k='mean over tasks of 1 - C(n-c,k)/C(n,k)', reference=REFERENCE,
            all_final_patches='official final patch verdict, including autosubmit',
            direct_submission='official success AND Submitted AND not autosubmitted; all assigned attempts remain in denominator',
            missing='full-cohort value is null when unidentified; lower/upper bound unknown verdicts by 0/1; complete-task estimates are explicitly separate',
            uncertainty='95% percentile paired task bootstrap; all seeds of a task stay together; conditional on observed repeats, not independent tasks or new-seed uncertainty'),
        bootstrap=bootstrap, methods=methods, comparisons=comparisons, runs=versions,
        records=rows, provenance=dict(inputs=inputs, argv=sys.argv, recorded_commands_executed=False))
    output.mkdir(parents=True, exist_ok=False)
    evaluator.write(output / 'results.json', result)
    columns = ['method', 'policy', 'metric', 'tasks', 'complete_tasks', 'repetitions', 'value', 'sd',
               'lower', 'upper', 'complete_task_mean', 'complete_task_sd']
    with (output / 'metrics.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for name, method in methods.items():
            for policy, summary in method['policies'].items():
                for metric, values in summary['metrics'].items():
                    writer.writerow(dict(method=name, policy=policy, metric=metric,
                        **{k: summary[k] for k in ('tasks', 'complete_tasks', 'repetitions')}, **values))
    print(f'Saved repeated success metrics: {output / "results.json"}')
    print(f'Saved table: {output / "metrics.csv"}')
