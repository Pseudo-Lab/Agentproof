import csv
import itertools
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import qat_sev_report as evaluator
from _evaluation import repeated_success as success


def test_pass_k_matches_enumerating_subsets_and_rejects_unsupported_k():
    for n in range(1, 8):
        for c in range(n + 1):
            trials = [1] * c + [0] * (n - c)
            for k in range(1, n + 1):
                samples = list(itertools.combinations(trials, k))
                assert success.pass_at_k(n, c, k) == pytest.approx(sum(any(s) for s in samples) / len(samples))
    with pytest.raises(ValueError):
        success.pass_at_k(3, 2, 4)


def test_missing_grades_remain_unknown_but_known_success_identifies_pass3():
    result = success.aggregate({'a': [1, None, 0], 'b': [0, 1, 1]}, [1, 2, 3])
    assert result['metrics']['success_rate']['value'] is None
    assert result['metrics']['success_rate']['lower'] == pytest.approx(.5)
    assert result['metrics']['success_rate']['upper'] == pytest.approx(2 / 3)
    assert result['metrics']['pass@3']['value'] == 1
    assert result['complete_tasks'] == 1
    assert result['incomplete_task_ids'] == ['a']
    assert result['metrics']['pass@2']['complete_task_mean'] == 1
    assert result['success_count_histogram'] == {'0': 0, '1': 0, '2': 1, '3': 0}
    assert result['metrics']['success_rate']['sd'] is None
    assert result['metrics']['success_rate']['complete_task_sd'] == pytest.approx(1 / 3 ** .5)


def test_success_sd_uses_run_rates_not_pooled_task_outcomes():
    result = success.aggregate({'a': [1, 1, 1], 'b': [0, 1, 1],
                                'c': [0, 0, 1], 'd': [0, 0, 0]}, [1])
    metric = result['metrics']['success_rate']
    assert [run['success_rate'] for run in result['per_run']] == [.25, .5, .75]
    assert metric['value'] == .5
    assert metric['sd'] == .25
    assert metric['complete_task_sd'] == .25
    single = success.aggregate({'a': [1], 'b': [0]}, [1])
    assert single['metrics']['success_rate']['value'] == .5
    assert single['metrics']['success_rate']['sd'] is None
    assert single['metrics']['success_rate']['complete_task_sd'] is None


def test_success_sd_does_not_drop_incomplete_runs_or_fill_unknowns():
    result = success.aggregate({'a': [1, None, 0], 'b': [0, 1, 1]}, [1])
    metric = result['metrics']['success_rate']
    assert metric['value'] is None
    assert metric['sd'] is None
    assert result['complete_tasks'] == 1
    assert metric['complete_task_mean'] == pytest.approx(2 / 3)
    assert metric['complete_task_sd'] == pytest.approx(1 / 3 ** .5)
    empty = success.aggregate({'a': [1, None, 0], 'b': [None, 1, 1]}, [1])
    assert empty['metrics']['success_rate']['complete_task_mean'] is None
    assert empty['metrics']['success_rate']['complete_task_sd'] is None


def test_direct_submission_keeps_failed_budget_exits_in_denominator():
    assert success.policy_success(1, 'TimeExceeded', True, 'direct_submission') == 0
    assert success.policy_success(None, 'TimeExceeded', True, 'direct_submission') == 0
    assert success.policy_success(None, 'Submitted', False, 'direct_submission') is None
    assert success.policy_success(1, 'Submitted', False, 'direct_submission') == 1
    assert success.policy_success(None, None, False, 'direct_submission') is None
    assert success.policy_success(1, 'TimeExceeded', True, 'all_final_patches') == 1


def test_bootstrap_pairs_tasks_and_excludes_ungraded_tasks_explicitly():
    a = {'a': [1, 1, 1], 'b': [0, 0, 0], 'c': [None, 0, 0]}
    b = {'a': [1, 1, 1], 'b': [0, 0, 0], 'c': [1, 1, 1]}
    result = success.paired_comparison(a, b, [1, 2, 3], 1000, 42)
    assert result['paired_complete_tasks'] == 2
    assert result['excluded_task_ids'] == ['c']
    assert result['metrics']['success_rate']['delta'] == 0
    assert result['metrics']['success_rate']['ci95'] == [0, 0]
    assert result['metrics']['pass@3']['full_cohort_delta_bounds'] == pytest.approx([-1 / 3, 0])
    assert result['task_groups'] == dict(left_only=[], right_only=[], both=['a'], neither=['b'])


def native_run(project, relative, seed, resolved):
    root = project / relative
    root.mkdir(parents=True)
    config = dict(agent=dict(system_template='same', wall_time_limit_seconds=600),
                  environment=dict(env={}), model=dict(model_name='openai/' + evaluator.MODEL_NAMES['qat'],
                                                       model_kwargs=dict(seed=seed)))
    (root / 'tasks.json').write_text(json.dumps([dict(instance_id='task', repo='owner/repo')]))
    (root / 'agent.yaml').write_text(yaml.safe_dump(config))
    (root / 'server.yaml').write_text(yaml.safe_dump({'max-model-len': 32768}))
    (root / 'experiment.yaml').write_text(yaml.safe_dump(dict(snapshot=['src'], workers=3, server={})))
    tool = root / 'frozen/src/tool.py'
    tool.parent.mkdir(parents=True)
    tool.write_text('# tool\n')
    source = root / 'run/task/task.traj.json'
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(dict(info=dict(config=config, exit_status='Submitted', submission='same patch'), messages=[])))
    grade = root / 'evaluation/logs/run/model/task'
    grade.mkdir(parents=True)
    (grade / 'patch.diff').write_text('same patch')
    (grade / 'report.json').write_text(json.dumps({'task': dict(resolved=resolved, patch_successfully_applied=True,
        tests_status={'PASS_TO_PASS': {'success': ['test'] if resolved else [], 'failure': [] if resolved else ['test']}})}))
    return source


def test_nested_runs_never_borrow_identical_patch_grades_from_siblings(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluator, 'ROOT', tmp_path)
    a = native_run(tmp_path, 'results/method/r1', 42, True)
    b = native_run(tmp_path, 'results/method/r2', 43, False)
    cache = {}
    for source, expected in [(a, 1), (b, 0)]:
        row = dict(instance_id='task', source_path=str(source), exit_status='Submitted', values={})
        evaluator.add_regression_metrics(row, evaluator.read(source), {}, cache)
        assert row['values']['resolution.rate'] == expected
        assert row['values']['regression.task_rate'] == 1 - expected
    (b.parents[2] / 'evaluation/logs/run/model/task/report.json').unlink()
    row = dict(instance_id='task', source_path=str(b), exit_status='Submitted', values={})
    evaluator.add_regression_metrics(row, evaluator.read(b), {}, {})
    assert row['values']['resolution.rate'] is None


@pytest.mark.parametrize('ks', [[1], [1, 2, 3]])
def test_cli_writes_reusable_results_without_altering_sources(tmp_path, monkeypatch, ks):
    sources = evaluator.command_sources()
    monkeypatch.setattr(evaluator, 'command_sources', lambda: sources)
    monkeypatch.setattr(evaluator, 'ROOT', tmp_path)
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/tool.py').write_text('# tool\n')
    paths = [f'results/method/r{i}' for i in range(1, 4)]
    for path, seed, verdict in zip(paths, [42, 43, 44], [True, False, False]):
        native_run(tmp_path, path, seed, verdict)
    config = tmp_path / 'success.yaml'
    config.write_text(yaml.safe_dump(dict(seeds=[42, 43, 44], k=ks, methods={'method': paths},
                                        bootstrap=dict(samples=1000, seed=42))))
    original = {str(p): evaluator.sha(p) for p in tmp_path.rglob('*') if p.is_file()}
    out = tmp_path / 'metrics'
    monkeypatch.setattr(sys, 'argv', ['qat_sev_report.py', '--success-config', str(config), '--output', str(out)])
    evaluator.main()
    result = evaluator.read(out / 'results.json')
    metrics = result['methods']['method']['policies']['all_final_patches']['metrics']
    assert result['schema'] == 'repeated_success_v3'
    assert result['primary_metric'] == 'success_rate'
    assert metrics['success_rate']['value'] == pytest.approx(1 / 3)
    assert metrics['success_rate']['sd'] == pytest.approx(1 / 3 ** .5)
    assert set(metrics) == {'success_rate', *(f'pass@{k}' for k in ks)}
    if 3 in ks:
        assert metrics['pass@2']['value'] == pytest.approx(2 / 3)
        assert metrics['pass@3']['value'] == 1
    assert result['methods']['method']['diagnostics']['per_run'][0]['exits'] == {'Submitted': 1}
    assert result['methods']['method']['diagnostics']['means']['regression.task_rate']['mean'] == pytest.approx(2 / 3)
    csv_rows = list(csv.DictReader((out / 'metrics.csv').open()))
    assert len(csv_rows) == 2 * (len(ks) + 1)
    for row in csv_rows:
        if row['metric'] == 'success_rate':
            assert float(row['sd']) == pytest.approx(1 / 3 ** .5)
            assert float(row['complete_task_sd']) == pytest.approx(1 / 3 ** .5)
    assert original == {p: evaluator.sha(p) for p in original}
    with pytest.raises(FileExistsError):
        evaluator.main()
    config.write_text(yaml.safe_dump(dict(seeds=[42, 43, 44], k=[1, 2, 3], methods={'method': [paths[0]] * 3})))
    with pytest.raises(ValueError, match='reused run'):
        success.write_report(evaluator, config, tmp_path / 'other', 'qat')


def _traj_with_actions(env, pairs):
    messages = [{'role': 'system', 'content': 'sys prompt text'}]
    actions = []
    for idx, (cmd, rc, raw) in enumerate(pairs):
        oi = len(messages)
        messages.append({'role': 'tool', 'content': raw, 'extra': {'raw_output': raw}})
        actions.append(dict(index=idx, message_index=oi - 1, observation_message_index=oi,
                            command=cmd, returncode=rc, observation_status='observed'))
    data = dict(info=dict(config=dict(environment=dict(env=env))), messages=messages)
    return data, actions


def test_prompt_breakdown_handles_tokenizer_and_missing_tokenizer():
    class FakeEnc:
        def __init__(self, n): self.ids = list(range(n))
    class FakeTok:
        def encode(self, text, add_special_tokens=False): return FakeEnc(len(text.split()))
    data = dict(messages=[
        {'role': 'system', 'content': 'one two three four'},
        {'role': 'user', 'content': 'task'},
    ])
    # 3 billed API responses even if action count (`calls`) differs (e.g. parallel tool calls / FormatError).
    responses = [{'prompt_tokens': 120}, {'prompt_tokens': 300}, {'prompt_tokens': 580}, {'prompt_tokens': None}]
    costs = dict(calls=5, prompt_tokens=1000)
    out = success.prompt_breakdown(data, costs, responses, FakeTok())
    assert out == {
        'prompt.billed_responses': 3,
        'prompt.first_call_tokens': 120,
        'prompt.system_tokens': 4,
        'prompt.system_tokens_cumulative': 12,
        'prompt.dynamic_tokens': 988,
    }
    assert out['prompt.system_tokens_cumulative'] + out['prompt.dynamic_tokens'] == costs['prompt_tokens']
    unbilled = success.prompt_breakdown(data, dict(calls=0, prompt_tokens=None), [], FakeTok())
    assert unbilled['prompt.billed_responses'] is None
    assert unbilled['prompt.system_tokens_cumulative'] is None
    assert unbilled['prompt.dynamic_tokens'] is None
    no_tok = success.prompt_breakdown(data, costs, responses, None)
    assert no_tok['prompt.billed_responses'] == 3
    assert no_tok['prompt.first_call_tokens'] == 120
    assert no_tok['prompt.system_tokens'] is None
    assert no_tok['prompt.system_tokens_cumulative'] is None
    assert no_tok['prompt.dynamic_tokens'] is None


def test_custom_tools_inactive_for_base_and_sss():
    env = {'ACI_TOOL_S': '0', 'ACI_TOOL_U': '0', 'ACI_TOOL_E': '0'}
    data, actions = _traj_with_actions(env, [('grep -rn foo .', 1, ''), ('pytest -q', 1, 'FAILED')])
    res = success.merge_custom_tools([success.measure_custom_tools(data, actions)])
    assert res['enabled'] == []
    assert res['custom_actions'] == 0
    assert res['failed_actions'] == 0
    assert res['failure_rate'] is None


def test_custom_tools_codestruct_classification_and_false_positive_guards():
    env = {'ACI_TOOL_S': '0', 'ACI_TOOL_U': '1', 'ACI_U_IMPLEMENTATION': 'codestruct',
           'ACI_TOOL_E': '1', 'ACI_E_IMPLEMENTATION': 'codestruct'}
    pairs = [
        # rc=0 logical errors
        ("editCode a.py replace_node f --replacement 'x'", 0,
         '❌ Error: Operation would create syntax errors: Syntax error at line 3: invalid syntax'),
        ("editCode a.py insert_node f 'x'", 0, '❌ Error: --replacement required for insert_node'),
        ("editCode a.py replace_node f --replacement 'x'", 0, "❌ Error: ❌ Selector 'f' not found in a.py"),
        ("str_replace a.py 'old' 'new'", 0, 'Error: String not found in file\nSearched for: Error: fake'),
        ("str_replace a.py 'old' 'new'", 0, 'Error: String appears 3 times in file. Must be unique.'),
        ("readCode missing.py", 0, 'Error: Path not found: /testbed/missing.py'),
        # unparseable unmatched-quote rc=2
        ("editCode a.py replace_node f --replacement 'unterminated", 2,
         "bash: -c: line 1: unexpected EOF while looking for matching `''"),
        # quote breakout after apply
        ("editCode a.py replace_node f --replacement 'broken", 2,
         "Warning: Ignoring unrecognized arguments: rest\n✅ Successfully executed replace_node on 'f'\nbash: -c: line 2: syntax error near unexpected token `('"),
        # benign: symbol containing 'Invalid' & normal zero-match lookup & downstream grep rc=1
        ("readCode a.py --selector InvalidURL", 0, "Found 2 match(es) for 'InvalidURL' in a.py:\nclass InvalidURL: pass"),
        ("readCode a.py --selector Missing", 0, "No match for 'Missing' in a.py."),
        ("readCode a.py --line-start 1 --line-end 10 | grep nope", 1, ''),
    ]
    data, actions = _traj_with_actions(env, pairs)
    res = success.merge_custom_tools([success.measure_custom_tools(data, actions)])
    assert res['custom_actions'] == 11
    assert res['failed_actions'] == 7
    assert res['applied_with_shell_error'] == 1
    assert res['empty_search_or_lookup'] == 1
    assert res['failure_types'] == {
        'argument_or_usage': 1,
        'shell_quoting_or_syntax': 1,
        'target_not_found_or_ambiguous': 3,
        'syntax_or_lint_rejection': 1,
        'path_or_file_error': 1,
        'other_error': 0,
    }


def test_custom_tools_sweagent_classification_and_compound_attribution():
    env = {'ACI_TOOL_S': '1', 'ACI_S_IMPLEMENTATION': 'sweagent', 'ACI_TOOL_U': '0',
           'ACI_TOOL_E': '1', 'ACI_E_IMPLEMENTATION': 'sweagent_lint'}
    pairs = [
        ('open -l 10 a.py', 1, 'Error: File -l not found'),
        ('open a.py:42', 1, 'Error: File a.py:42 not found'),
        ('open nope.py', 1, 'Error: File nope.py not found'),
        ('edit 1:2', 1, 'Usage: edit <start_line>:<end_line>'),
        # compound open (ok) + edit (lint fail): blame edit only, not open
        ("open a.py 10\nedit 10:12 <<'EOF'\nbad\nEOF", 1,
         '[File: a.py (20 lines total)]\nYour proposed edit has introduced new syntax error(s). Please read'),
        # edit applied, trailing end_of_edit returns rc=127 -> applied_with_shell_error, not failed
        ("edit 1:2 <<'EOF'\nok\nEOF\nend_of_edit", 127,
         'File updated. Please review the changes and make sure they are correct\nbash: line 4: end_of_edit: command not found'),
        # benign empty search
        ('search_file needle a.py', 0, 'No matches found for "needle" in a.py'),
        ('search_dir needle missing_dir', 0, 'Directory missing_dir not found'),
    ]
    data, actions = _traj_with_actions(env, pairs)
    res = success.merge_custom_tools([success.measure_custom_tools(data, actions)])
    assert res['custom_actions'] == 8
    assert res['failed_actions'] == 6
    assert res['applied_with_shell_error'] == 1
    assert res['empty_search_or_lookup'] == 1
    assert res['tools']['open']['actions'] == 4
    assert res['tools']['open']['failures'] == 3
    assert res['tools']['edit']['actions'] == 3
    assert res['tools']['edit']['failures'] == 2
    assert res['tools']['edit']['applied_with_shell_error'] == 1
    assert res['failure_types'] == {
        'argument_or_usage': 3,
        'shell_quoting_or_syntax': 0,
        'target_not_found_or_ambiguous': 0,
        'syntax_or_lint_rejection': 1,
        'path_or_file_error': 2,
        'other_error': 0,
    }
