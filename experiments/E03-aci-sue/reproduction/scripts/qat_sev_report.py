#!/usr/bin/env python3
"""Phase evaluation and complete cost scorecard; never run recorded commands.

Reuses process_evaluation, reference_line_score, and the CPU study's read-only
prefix boundary for explicitly requested legacy local_v2 audits. phase_v1 is the
default; --from-measurements rebuilds the complete report without model replay.
QAT remains the default; explicit BF16 catalogs support historical log analysis.
--status RUN [RUN ...] reads existing runs without creating report files or
running models/tests. It uses the same grade joins and cost/outcome functions.
--compare-config YAML also compares saved settings with a current experiment.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import statistics
import sys

from _evaluation import process_evaluation as process
from _evaluation import command_outcomes, verification_metrics
from _evaluation.post_edit_reads import interrupts_version
from _evaluation.trajectory_diagnosis import prepare_sources, reference_line_score

ROOT = Path(__file__).resolve().parents[1]
MODEL_NAMES = {'qat': 'google/gemma-4-31B-it-qat-w4a16-ct', 'bf16': 'google/gemma-4-31B-it'}
HISTORY = ROOT / 'results/sev-history-20261109'
REPEAT = ROOT / 'results/qat-edit-filter-v10-v13-repeat100-20261108'
ROLES = ['Exploration', 'Editing', 'Verification', 'Mixed', 'Other', 'Unknown']
COSTS = ['elapsed_seconds', 'calls', 'prompt_tokens', 'completion_tokens',
         'peak_prompt_tokens', 'observation_tokens']
SEARCH = ['S1_block', 'S1_line', 'S2_outer', 'S3_addressed_error', 'S3_adjudication']
OUTCOME_LABELS = {
    'resolved': '문제 해결',
    'empty_patch': '빈 패치',
    'patch_apply_failed': '패치 적용 실패',
    'issue_only': '이슈 미해결만 (F2P 실패·P2P 통과)',
    'regression_only': '회귀 실패만 (F2P 통과·P2P 실패)',
    'issue_and_regression': '이슈 미해결 + 회귀 실패',
    'unassessable': '검증·세부 판정 불가',
}
TERMINATION_LABELS = {'submitted': '제출', 'timeout': '시간 초과', 'context': '문맥 초과', 'other': '기타', 'unknown': '종료 기록 없음'}
# Stable mandatory panels: changing one metric must never hide whole-run costs.
REPORT_SCHEMA = 'qat_scorecard_v7'
REPORT_PANELS = [
    ('문제 해결 · 최종 공식 채점', [
        ('resolution.rate', 'Issue resolution(%)', 100),
        ('resolution.measured_fraction', '해결 여부 판정 가능(%)', 100),
    ]),
    ('Search 품질 · 단계와 전체 비용', [
        ('S1_block', 'S1 블록 노출(%)', 100),
        ('S1_line', 'S 참조 줄 노출(%)', 100),
        ('S_reference_reached', 'S 참조 도달 문제(%)', 100),
        ('S_first_hit_calls', '첫 참조까지 호출*', 1),
        ('phase.S.calls', 'S 호출', 1),
        ('phase.S.measured_seconds', 'S 관측 시간(s)', 1),
        ('calls', '전체 호출', 1),
        ('elapsed_seconds', '전체 시간(s)', 1),
    ]),
    ('Context · 입력과 출력 비용', [
        ('phase.S.prompt_tokens', 'S 누적 입력(k)', .001),
        ('phase.S.observation_tokens', 'S 도구 출력(k)', .001),
        ('prompt_tokens', '전체 누적 입력(k)', .001),
        ('observation_tokens', '전체 도구 출력(k)', .001),
        ('completion_tokens', '전체 모델 생성(k)', .001),
        ('peak_prompt_tokens', '최대 입력 문맥(k)', .001),
    ]),
]
REPORT_PANELS += [
    ('실패율 · 전체 실행과 최종 공식 P2P', [
        ('tool.failure_rate', 'Tool failure(%)', 100),
        ('tool.measured_fraction', 'Tool 판정 가능(%)', 100),
        ('termination.timeout', 'Timeout 종료(%)', 100),
        ('termination.context', 'Context 초과 종료(%)', 100),
        ('regression.task_rate', '회귀 발생 문제(%)', 100),
        ('regression.test_rate', 'P2P 실패 비율(%)', 100),
    ]),
    ('명령 실행 결과 · bash 호출 단위', [
        ('command.exit_zero', '종료 0', 1), ('command.exit_nonzero', '종료 비0', 1),
        ('command.unknown', '종료 판정 불가', 1), ('command.not_executed', '미실행', 1),
        ('command.terminal_submit', '종료 결과 없는 제출', 1),
    ]),
    ('편집 적용 · 변경 없음 또는 오류면 실패', [
        ('edit.attempts', '편집 시도', 1),
        ('edit.success', '변경 있음 + 종료 0', 1),
        ('edit.failure', '변경 없음 또는 오류', 1),
        ('edit.missing', '판정 근거 누락', 1),
    ]),
]
REPORT_PANELS += [('Verification · 고정 코드 쌍의 독립 근거', [
    ('V1', 'V1 새 실패 탐지 recall(%)', 100),
    ('V2', 'V2 새 실패 경고 precision(%)', 100),
    ('V3', 'V3 변경 줄 실제 실행(%)', 100),
    ('V4', 'V4 실패 ID·버전·상태 전달(%)', 100),
    ('phase.V.calls', 'V 단계 호출', 1),
    ('phase.V.measured_seconds', 'V 단계 관측 시간(s)', 1),
    ('phase.V.prompt_tokens', 'V 누적 입력(k)', .001),
    ('phase.V.observation_tokens', 'V 도구 출력(k)', .001),
])]
REPORT_KEYS = [key for _, columns in REPORT_PANELS for key, _, _ in columns]
UNAVAILABLE = {
    'S2': 'Full pre-render candidate inventory absent. Raw stdout is already transformed; outer retention is only a partial diagnostic.',
    'S3': 'No exhaustive source-claim inventory across formats/current versions. Explicit addressed claims in the read-only prefix are audited separately.',
    'E1': 'No independent expected valid edit outcome for every proposed edit.',
    'E2': 'No native-interpreter syntax results on every immediate before/after source pair.',
    'E3': 'No independent public-test before/after outcomes at each immediate edit boundary.',
    'E+': 'Same missing immediate before/after public-test outcomes as E3.',
    'E4': 'No complete independently captured before/after diff for all edits. Printed diff alone cannot establish its own recall.',
    'E5': 'No independently adjudicated edit-error inventory paired with feedback.',
}


def read(path):
    return json.loads(Path(path).read_text())


def write(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def object_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate_model_family(data, family, *, model_name=None):
    name = data['info']['config']['model']['model_name'].removeprefix('openai/')
    expected = model_name.removeprefix('openai/') if model_name else MODEL_NAMES[family]
    if name != expected:
        raise ValueError(f'model family mismatch: expected {model_name or family}, observed {name}')


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def ratio(n, d):
    return n / d if d else None


def repetition_stats(values):
    """Input is ONE task-mean per run, never individual tasks or GPU shards."""
    values = [v for v in values if v is not None]
    return dict(mean=mean(values), sd=statistics.stdev(values) if len(values) > 1 else None,
                measured_runs=len(values))


def add_report_metrics(row):
    """Derive stage summaries from stored evidence, preserving all old values."""
    score = row['search'].get('union_score')
    hit = next((e['action'] for e in row['search']['events'] if e.get('reference_lines', 0) > 0), None)
    row['values'].update(S_reference_reached=int(score['gold_lines_shown'] > 0) if score else None,
                         S_first_hit_calls=hit)
    missing = set(REPORT_KEYS) - row['values'].keys()
    if missing:
        raise ValueError('required scorecard metrics absent: ' + ', '.join(sorted(missing)))


def add_failure_metrics(row):
    """One bash action: observed nonzero OR unchanged edit; no text heuristics."""
    edits = {e['action']: e for e in row['edit_applications']}
    counts = Counter(success=0, failure=0, missing=0, excluded=0)
    for event in row['command_outcomes']['events']:
        process_state = event['process_outcome']
        edit = edits.get(event['action_index'])
        if process_state in {'not_executed', 'terminal_submit'}:
            state = 'excluded'
        elif process_state == 'exit_nonzero' or edit and edit.get('failed') is True:
            state = 'failure'
        elif edit:
            state = 'success' if edit.get('failed') is False else 'missing'
        else:
            state = 'success' if process_state == 'exit_zero' else 'missing'
        event['tool_outcome'] = state
        counts[state] += 1
    measured = counts['success'] + counts['failure']
    row['values'].update({f'tool.{key}': value for key, value in counts.items()})
    row['values'].update({'tool.failure_rate': ratio(counts['failure'], measured),
        'tool.measured_fraction': ratio(measured, measured + counts['missing']),
        'termination.timeout': int(row['exit_status'] == 'TimeExceeded') if row.get('exit_status') else None,
        'termination.context': int(row['exit_status'] == 'ContextWindowExceededError') if row.get('exit_status') else None})


def evaluation_root(source):
    """Keep native repetitions' grades inside their own run, even under a shared parent."""
    source = Path(source)
    for parent in source.parents:
        if (parent / 'tasks.json').is_file() and source.is_relative_to(parent / 'run'):
            return parent
    return next((p for p in source.parents if p.parent == ROOT / 'results'), source.parent.parent)


def add_regression_metrics(row, data, inputs, report_paths):
    """Join existing official final grades by instance AND exact submitted patch.

    Supports the study's captured-state JSON and native harness report.json.
    Never grades a patch or uses test labels in the agent/selector.
    """
    values = {'regression.task_rate': None, 'regression.test_rate': None}
    audit = dict(reason='no_matching_final_grade', passed=None, failed=None)
    patch = data.get('info', {}).get('submission') or ''
    iid = row['instance_id']
    source = Path(row['source_path'])
    root = evaluation_root(source)
    patch_hash = hashlib.sha256(patch.encode()).hexdigest()
    def load(path):
        inputs[str(path.resolve())] = sha(path)
        return read(path)
    reports = []
    native_patch_failure = False
    if not patch:
        audit['reason'] = 'empty_submission'
    else:
        state_path = root/'evaluation-results'/f'{iid}-{patch_hash[:24]}.json'
        if state_path.exists():
            state = load(state_path)
            if state['instance_id'] != iid or state['patch_sha256'] != patch_hash:
                raise ValueError('final grade patch identity mismatch: '+str(state_path))
            artifact = Path(state['patch_path'])
            inputs[str(artifact.resolve())] = sha(artifact)
            if inputs[str(artifact.resolve())] != patch_hash:
                raise ValueError('graded patch changed: '+str(artifact))
            reports.append((state_path, state.get('report') or {}))
            # The official harness raises before writing report.json when every
            # patch-application attempt fails. Accept only its exact terminal
            # marker, paired with the same patch in that native log directory.
            if not state.get('report') and (state.get('result') or {}).get('completed') is False and state.get('log_dir'):
                log_dir = Path(state['log_dir'])
                native_patch, log = log_dir/'patch.diff', log_dir/'run_instance.log'
                if native_patch.is_file() and log.is_file():
                    inputs[str(native_patch.resolve())] = sha(native_patch)
                    if inputs[str(native_patch.resolve())] != patch_hash:
                        raise ValueError('native grading log patch identity mismatch: ' + str(native_patch))
                    inputs[str(log.resolve())] = sha(log)
                    text = log.read_text(errors='replace')
                    marker = r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+ - INFO - >>>>> '
                    if (re.search(marker + r'Patch Apply Failed:\s*$', text, re.M)
                            and not re.search(marker + r'Applied Patch:\s*$', text, re.M)):
                        native_patch_failure = True
                        reports.append((log, dict(patch_successfully_applied=False, resolved=False)))
        else:
            if root not in report_paths:
                report_paths[root] = list(root.rglob('report.json'))
            for path in report_paths[root]:
                artifact = path.parent/'patch.diff'
                if path.parent.name != iid or not artifact.exists() or sha(artifact) != patch_hash:
                    continue
                item = load(path).get(iid)
                if item is not None:
                    inputs[str(artifact.resolve())] = patch_hash
                    reports.append((path, item))
        observed = []
        for path, item in reports:
            panel = (item.get('tests_status') or {}).get('PASS_TO_PASS') or {}
            passed, failed = panel.get('success'), panel.get('failure')
            audit.update(reason='patch_not_applied_or_no_p2p', report=str(path))
            if item.get('patch_successfully_applied') is not True or not isinstance(passed, list) or not isinstance(failed, list):
                continue
            if len(set(passed)) != len(passed) or len(set(failed)) != len(failed) or set(passed) & set(failed):
                raise ValueError('duplicate/conflicting P2P IDs: '+str(path))
            if passed or failed:
                observed.append((set(passed), set(failed), path))
        if observed:
            passed, failed, path = observed[0]
            if any((p, f) != (passed, failed) for p, f, _ in observed[1:]):
                raise ValueError('conflicting final P2P grades for identical patch')
            values.update({'regression.task_rate': int(bool(failed)),
                           'regression.test_rate': ratio(len(failed), len(passed) + len(failed))})
            audit.update(reason='official_final_p2p', report=str(path), passed=len(passed), failed=len(failed))
    row['values'].update(values)
    row['regression'] = dict(audit, patch_sha256=patch_hash)
    # Requested task resolution uses the same exact-patch official grade join.
    # Empty submissions and explicit patch-application failures remain unresolved;
    # absent grades must never become successes or disappear from the denominator.
    resolved = 0 if not patch else None
    resolution_reason = 'empty_submission' if not patch else 'no_matching_final_grade'
    verdicts = []
    for path, item in reports:
        if item.get('patch_successfully_applied') is False:
            if item.get('resolved') is True:
                raise ValueError('resolved grade has unapplied patch: ' + str(path))
            verdicts.append((0, path))
        elif item.get('patch_successfully_applied') is True and isinstance(item.get('resolved'), bool):
            verdicts.append((int(item['resolved']), path))
    if verdicts:
        resolved = verdicts[0][0]
        if any(value != resolved for value, _ in verdicts[1:]):
            raise ValueError('conflicting final resolution grades for identical patch')
        resolution_reason = 'official_final_grade'
    row['values'].update({'resolution.rate': resolved,
                          'resolution.measured_fraction': int(resolved is not None)})
    row['resolution'] = dict(reason=resolution_reason, resolved=resolved,
                             patch_sha256=patch_hash, reports=[str(path) for _, path in verdicts])
    row['failure_analysis'] = classify_final_outcome(row, reports, not patch, native_patch_failure)
    row['recovery_audit'] = audit_recovered_submission(row, data, root, inputs, report_paths)


def audit_recovered_submission(row, data, root, inputs, cache):
    """Read-only trace -> final-state mapping -> native grading patch audit."""
    if row.get('exit_status') not in {'TimeExceeded', 'LimitsExceeded', 'ContextWindowExceededError'}:
        return None
    patch = data.get('info', {}).get('submission') or ''
    digest = hashlib.sha256(patch.encode()).hexdigest()
    terminal = next((m.get('extra', {}) for m in reversed(data.get('messages', []))
                     if m.get('role') == 'exit'), {})
    result = dict(autosubmitted=terminal.get('autosubmitted'), empty_patch=not bool(patch),
                  terminal_patch_matches=None, final_mapping_matches=None,
                  captured_patch_matches=None, native_patch_matches=None)
    if 'submission' in terminal:
        result['terminal_patch_matches'] = terminal['submission'] == patch
        if not result['terminal_patch_matches']:
            raise ValueError('recovery terminal/submission mismatch: ' + row['source_path'])
    finals = root/'evaluation-finals.json'
    if finals.is_file():
        key = ('final-mapping', str(root))
        if key not in cache:
            inputs[str(finals.resolve())] = sha(finals)
            records = read(finals)
            index = {(r['study'], r['arm'], r['instance_id']): r for r in records}
            if len(index) != len(records):
                raise ValueError('duplicate final evaluation mapping')
            cache[key] = index
        item = cache[key].get((row['study'], row['arm'], row['instance_id']))
        result['final_mapping_matches'] = bool(item and item.get('empty_patch') == (not bool(patch))
            and (not patch or item.get('key') == f"{row['instance_id']}-{digest[:24]}"))
        if not result['final_mapping_matches']:
            raise ValueError('recovery final evaluation mapping mismatch: ' + row['source_path'])
    state_path = root/'evaluation-results'/f"{row['instance_id']}-{digest[:24]}.json"
    if patch and state_path.is_file():
        inputs[str(state_path.resolve())] = sha(state_path)
        state = read(state_path)
        captured = Path(state['patch_path'])
        inputs[str(captured.resolve())] = sha(captured)
        result['captured_patch_matches'] = (state['instance_id'] == row['instance_id']
            and state['patch_sha256'] == digest and sha(captured) == digest)
        if not result['captured_patch_matches']:
            raise ValueError('recovery captured patch mismatch')
        if state.get('log_dir'):
            native = Path(state['log_dir'])/'patch.diff'
            if native.is_file():
                inputs[str(native.resolve())] = sha(native)
                result.update(native_patch_matches=sha(native) == digest,
                              native_patch=str(native), grade=str(state_path))
                if not result['native_patch_matches']:
                    raise ValueError('recovery native grading patch mismatch')
    elif patch:
        # Historical runs predate captured-state grading; their exact native
        # patch/report pair is still sufficient to confirm actual evaluation.
        if root not in cache:
            cache[root] = list(root.rglob('report.json'))
        for grade in cache[root]:
            native = grade.parent/'patch.diff'
            if grade.parent.name == row['instance_id'] and native.is_file() and sha(native) == digest:
                inputs[str(native.resolve())] = digest
                inputs[str(grade.resolve())] = sha(grade)
                result.update(native_patch_matches=True, native_patch=str(native), grade=str(grade))
                break
    return result


def classify_final_outcome(row, reports, empty_patch=False, native_patch_failure=False):
    """MECE final-outcome x terminal-status diagnostic; no causal attribution.

    F2P/P2P are official panel verdicts. The official failure lists can include
    unobserved tests; this classification does not certify assertion execution.
    In particular, patch_successfully_applied=False in a native report can also
    mean test-log/reset/runner failure, so only the exact apply-failure evidence
    above establishes a rejected patch.
    """
    status = row.get('exit_status')
    termination = {'Submitted': 'submitted', 'TimeExceeded': 'timeout',
                   'ContextWindowExceededError': 'context'}.get(status, 'other' if status else 'unknown')
    result = dict(schema='failure_partition_v1', termination=termination,
                  exit_status=status, outcome='unassessable', reason='missing_or_incomplete_panels', panels={})
    resolved = row['values'].get('resolution.rate')
    if resolved == 1:
        result.update(outcome='resolved', reason='official_resolved')
    elif empty_patch:
        result.update(outcome='empty_patch', reason='empty_final_submission')
    elif native_patch_failure:
        result.update(outcome='patch_apply_failed', reason='native_patch_apply_failure')
    elif resolved == 0:
        observed = []
        for path, item in reports:
            if item.get('patch_successfully_applied') is not True:
                continue
            panels = {}
            for key in ('FAIL_TO_PASS', 'PASS_TO_PASS'):
                panel = (item.get('tests_status') or {}).get(key) or {}
                passed, failed = panel.get('success'), panel.get('failure')
                if not isinstance(passed, list) or not isinstance(failed, list) or not passed and not failed:
                    break
                if len(set(passed)) != len(passed) or len(set(failed)) != len(failed) or set(passed) & set(failed):
                    raise ValueError('duplicate/conflicting panel IDs: ' + str(path))
                panels[key] = dict(passed=len(passed), failed=len(failed))
            if len(panels) == 2:
                observed.append((panels, str(path)))
        if observed:
            panels, path = observed[0]
            if any(p != panels for p, _ in observed[1:]):
                raise ValueError('conflicting final diagnostic panels')
            f2p, p2p = (bool(panels[k]['failed']) for k in ('FAIL_TO_PASS', 'PASS_TO_PASS'))
            outcome = {(True, False): 'issue_only', (False, True): 'regression_only',
                       (True, True): 'issue_and_regression'}.get((f2p, p2p), 'unassessable')
            result.update(outcome=outcome, reason='official_panels' if f2p or p2p else 'verdict_panel_conflict',
                          panels=panels, report=path)
    else:
        result['reason'] = 'final_verdict_missing'
    return result


def scorecard_contract():
    return dict(schema=REPORT_SCHEMA, scope='phase_v1', panels=[dict(title=title, columns=[dict(key=k,label=label,display_scale=scale) for k,label,scale in columns]) for title,columns in REPORT_PANELS],
                aggregation='task values -> per-run mean -> mean and sample SD of run means; n=1 SD undefined',
                missing='NA retained with measured task/run denominators; never replaced by zero',
                resolution='official resolved tasks / all assigned tasks; empty submissions and explicit patch-application failures count as unresolved; a run with missing final verdicts has NA resolution rate and an explicit measured fraction',
                failures=dict(tool='per-task failed / (failed + successful) bash actions; nonzero exit OR unchanged edit; missing and unexecuted calls excluded and counted',
                    termination='TimeExceeded and ContextWindowExceededError exact terminal statuses / recorded-status tasks; command timeouts are tool failures, not task timeout exits',
                    regression='official final P2P: tasks with >=1 failure / tasks with applied patch and >=1 graded P2P; also mean per-task failed / (passed + failed)',
                    evidence='final grade matched by instance ID and exact submitted patch SHA256; empty, unapplied, missing and zero-P2P grades stay NA',
                    interpretation='nonzero includes test failures and grep no-match; not an interface-misuse rate; official P2P is separate from independent public-panel V1--V4'),
                time='elapsed_seconds is the complete recorded per-task elapsed time; phase.S.measured_seconds sums recorded intervals and excludes unknown intervals',
                first_hit='conditional mean among tasks exposing any reference line before the first edit; always paired with reached fraction',
                command_outcomes=dict(schema=command_outcomes.SCHEMA, unit='one native bash action, not shell subcommands',
                    process='exit_zero + exit_nonzero + unknown + not_executed + terminal_submit = calls',
                    editor='failure = unchanged OR observed nonzero return code; success = changed AND observed zero',
                    coverage='Existing phase classifier identifies edit attempts independently of effects. Snapshot pairs apply only to single-action responses. Missing evidence stays missing; old receipt diagnostics are not performance metrics.'),
                verification=dict(schema=verification_metrics.SCHEMA,
                    evidence='--verification-evidence: immutable code pair, independent public panel, native reports, current trace, exact final observation',
                    aggregation='sum event numerators/denominators within task; task mean within run; mean and sample SD across runs',
                    undefined='no confirmed positives / no adjudicable warnings / no executable changed lines / no raw failures; never perfect by default',
                    scope='reference public panel or selector union, never silently pooled; test IDs remain literal',
                    costs='phase.V includes all non-edit actions after first edit; event audit has separate actual test counts and recorded online/preparation costs'),
                context='cumulative prompt input, actual tool-observation output, model completion output and per-task maximum prompt context are separate measures')


def method(study, arm):
    if study == 'Original100':
        return {'QAT/B': 'BASE', 'QAT/G': 'Search-only', 'QAT/Vtests': 'V-only', 'QAT/PUSH': 'PUSH-original'}[arm]
    if study == 'QAT-alpha20':
        return {'B': 'BASE', 'Complete': 'PUSH+Complete'}.get(arm, arm if arm == 'PUSH' else 'PUSH+' + arm)
    if arm == 'B':
        return 'PUSH-fresh-controls'
    if study == 'QAT-PairedV100':
        return 'PUSH+PairedV'
    if study.startswith('QAT-Edit-'):
        return 'PUSH+Edit-' + study.removeprefix('QAT-Edit-').removesuffix('-100').removesuffix('100')
    if study.startswith('QAT-V'):
        return 'PUSH+' + study.split('-')[1]
    raise ValueError((study, arm))


def catalog(inputs):
    hist_path = HISTORY / 'tasks.json'
    inputs[str(hist_path)] = sha(hist_path)
    records = [dict(r, method=method(r['study'], r['arm'])) for r in read(hist_path)
               if r['study'].startswith('QAT') or r['study'] == 'Original100' and r['arm'].startswith('QAT/')]
    for arm in ['C00', 'S10', 'U01']:
        for path in sorted((ROOT / 'results/qat-su-ablation100-20261101' / arm).glob('*/*.traj.json')):
            records.append(dict(study='QAT-SU100', arm=arm, method={'C00': 'Search-format-control', 'S10': 'Search-selection', 'U01': 'Search-representation'}[arm],
                                instance_id=path.parent.name, source_path=str(path.resolve()), source_sha256=sha(path)))
    for version in ['v10', 'v13']:
        for path in sorted((REPEAT / 'conditions' / version).glob('*/*.traj.json')):
            records.append(dict(study='QAT-Edit-repeat100', arm=version, method='PUSH+Edit-' + version,
                                instance_id=path.parent.name, source_path=str(path.resolve()), source_sha256=sha(path)))
    identities = [(r['study'], r['arm'], r['instance_id']) for r in records]
    assert len(identities) == len(set(identities)), 'GPU shards or repeated source group duplicated'
    hashes = [r['source_sha256'] for r in records]
    assert len(hashes) == len(set(hashes)), 'same trajectory included twice'
    assert len(records) == 3040, len(records)
    return records


def explicit_catalog(path, inputs):
    """Use a sealed run manifest without adding studies to the historical catalog."""
    path = Path(path).resolve()
    inputs[str(path)] = sha(path)
    records = read(path)
    if not isinstance(records, list) or not records:
        raise ValueError('catalog must be a nonempty JSON list')
    required = {'study', 'arm', 'method', 'instance_id', 'source_path', 'source_sha256'}
    identities, hashes = set(), set()
    for row in records:
        if not required <= row.keys():
            raise ValueError('catalog record missing required fields')
        identity = (row['study'], row['arm'], row['instance_id'])
        if identity in identities or row['source_sha256'] in hashes:
            raise ValueError('duplicate task/run or trajectory in catalog')
        source = Path(row['source_path'])
        if not source.is_absolute() or sha(source) != row['source_sha256']:
            raise ValueError('catalog requires absolute, hash-matching source paths')
        identities.add(identity)
        hashes.add(row['source_sha256'])
    return records


def cost_cache(inputs):
    path = HISTORY / 'provenance.json'
    inputs[str(path)] = sha(path)
    cached = {}
    for spec in read(path)['argv']['report']:
        study, directory = spec.split('=', 1)
        if not (study.startswith('QAT') or study == 'Original100'):
            continue
        p = ROOT / directory / 'trials.json'
        inputs[str(p)] = sha(p)
        for row in read(p):
            cached[row['source_sha256']] = row
    return cached


def readonly_audit(actions, parser):
    # Adapt native actions to the old parser's input, without changing its policy.
    messages = []
    for action in actions:
        identity = str(action['index'])
        messages.extend([dict(role='assistant', tool_calls=[dict(id=identity, function=dict(arguments=json.dumps(dict(command=action['command'] or ''))))]),
                         dict(role='tool', tool_call_id=identity, content=action['observation'])])
    _, audit = parser.safe_prefix_steps(dict(messages=messages), Path('/testbed'))
    return audit


def addressed_claims(module, source, command, observation):
    """Explicit path+line or numbered single-file claims only; no inferred truth.

    This does not claim to enumerate unnumbered or structured metadata claims.
    Abbreviated lines and unresolved/ambiguous paths remain unknown.
    """
    command_paths = {p for token in module.TOKEN.findall(command) for p in source.resolve(token)}
    counts = Counter(correct=0, incorrect=0, unknown=0, supported_claims=0)
    errors = []
    numbered_grep = bool(re.search(r'\bgrep\b', command) and re.search(r'(?:^|\s)-[A-Za-z]*n[A-Za-z]*(?:\s|$)', command))
    for segment in module.SEGMENT.finditer(observation):
        current = None
        tag_active = False
        segment_lines = segment.group(2).splitlines()
        for line_index, line in enumerate(segment_lines):
            if m := module.FILE_TAG.search(line):
                paths = source.resolve(m.group(1))
                current = paths[0] if len(paths) == 1 else None
                tag_active = True
                continue
            if m := module.GREP_PATH.match(line):
                paths, number, content = source.resolve(m.group(1)), int(m.group(2)), m.group(3)
            else:
                # wc counts and numeric source literals are not source addresses.
                if not tag_active and not numbered_grep:
                    continue
                m = next((x for pattern in module.NUMBERED if (x := pattern.match(line))), None)
                if m is None:
                    continue
                paths, number, content = ([current] if current else [] if tag_active else sorted(command_paths)), int(m.group(1)), m.group(2)
                # grep -n after a pipeline numbers stdin, not repository lines.
                if not tag_active and '|' in command:
                    paths = []
            counts['supported_claims'] += 1
            if len(paths) != 1 or '…' in content or '[truncated]' in content:
                counts['unknown'] += 1
                continue
            lines = source.lines(paths[0])
            if 0 < number <= len(lines) and module.norm(lines[number-1]) == module.norm(content):
                counts['correct'] += 1
            elif (line_index == len(segment_lines)-1 and not segment.group(2).endswith('\n')
                  and 0 < number <= len(lines) and lines[number-1].startswith(content)):
                # The native character cap may cut a line without a marker.
                counts['unknown'] += 1
            else:
                counts['incorrect'] += 1
                errors.append(dict(path=paths[0], line=number, output=content,
                                   expected=lines[number-1] if 0 < number <= len(lines) else None))
    return dict(counts), errors


def phase_partition(actions, responses):
    """First attempted product edit ends S, even on failure; helper preparation does not.

    E contains attempted edits. V contains subsequent non-edit actions through
    submission (including reads/recovery), not just test commands. A response
    spanning several action phases keeps its shared cost under Mixed.
    """
    first = next((a for a in actions if interrupts_version(a)), None)
    boundary = first['response_index'] if first else len(responses)
    action_phases = {a['index']: 'S' if a['response_index'] < boundary else 'E' if interrupts_version(a) else 'V' for a in actions}
    response_phases = {}
    for r in responses:
        phases = {action_phases[i] for i in r['action_indices']}
        response_phases[r['index']] = (next(iter(phases)) if len(phases) == 1 else 'Mixed' if phases else 'S' if r['index'] < boundary else 'V')
    return first, action_phases, response_phases


def phase_costs(actions, responses, action_phases, response_phases, tokenizer):
    values = {}
    for phase in ['S', 'E', 'V', 'Mixed']:
        aa = [a for a in actions if action_phases[a['index']] == phase]
        rr = [r for r in responses if response_phases[r['index']] == phase]
        output = [len(tokenizer.encode(a['observation'], add_special_tokens=False).ids) for a in aa if a['observation'] is not None]
        output += [len(tokenizer.encode(r['control_feedback'], add_special_tokens=False).ids) for r in rr if r['control_feedback'] is not None]
        intervals = [r[k] for r in rr for k in ['model_interval_seconds', 'tool_interval_seconds']]
        values.update({f'phase.{phase}.calls': len(aa), f'phase.{phase}.responses': len(rr),
                       f'phase.{phase}.observation_tokens': sum(output),
                       f'phase.{phase}.measured_seconds': sum(t for t in intervals if t is not None),
                       f'phase.{phase}.unmeasured_intervals': sum(t is None for t in intervals),
                       f'phase.{phase}.missing_prompt_usage': sum(r['prompt_tokens'] is None for r in rr)})
        for key in ['prompt_tokens', 'completion_tokens']:
            values[f'phase.{phase}.{key}'] = process.total(r[key] for r in rr) if rr else 0
    return values


def phase_search_metrics(actions, responses, module, source_blocks, tokenizer):
    first, action_phases, response_phases = phase_partition(actions, responses)
    eligible = [a for a in actions if action_phases[a['index']] == 'S']
    result = dict(eligible_requests=len(eligible), all_search_requests=len(actions), events=[],
                  boundary=dict(first_edit_action=first['index'] if first else None,
                                command=first['command'] if first else None,
                                no_edit_attempt=first is None),
                  audit=dict(no_edit_attempt=int(first is None),
                             uncertain_before_edit=sum(a['classification_uncertain'] or a['parse_error'] for a in eligible),
                             missing_observations=sum(a['observation'] is None and a.get('observation_status') != 'terminal_submit_without_tool_observation' for a in eligible)),
                  phase_costs=phase_costs(actions, responses, action_phases, response_phases, tokenizer),
                  values={k: None for k in SEARCH})
    if source_blocks is None:
        result['status'] = 'base_source_unverified'
        return result
    source, ranges = source_blocks
    blocks = [{(p,n) for n in span} for p, spans in ranges.items() for span in spans]
    gold = set().union(*blocks)
    wanted = set(ranges)
    for a in eligible:
        for token in module.TOKEN.findall((a['command'] or '')+'\n'+(a['observation'] or '')):
            wanted.update(source.resolve(token, fetched_only=False))
    source.fetch(wanted)
    seen = set()
    for a in eligible:
        shown = module.visible_lines(a['command'] or '', a['observation'] or '', source)
        seen.update(shown)
        result['events'].append(dict(action=a['index'], role=a['role'], reference_lines=len(shown & gold)))
    score = reference_line_score(seen, gold, blocks)
    result.update(status='observed_pre_first_edit_phase', union_score=score,
                  observation_tokens_per_request=ratio(result['phase_costs']['phase.S.observation_tokens'],len(eligible)),
                  tool_seconds_per_request=mean(a['tool_interval_seconds'] for a in eligible))
    result['values'].update(S1_block=score['block_recall'], S1_line=score['line_recall'])
    return result


def search_metrics(data, actions, module, source_blocks, parser, tokenizer):
    audit = readonly_audit(actions, parser)
    eligible = [a for a in actions if a['role'] == 'Exploration' and a['index'] <= audit.get('full_readonly_steps', 0)]
    result = dict(audit=audit, eligible_requests=len(eligible), all_search_requests=sum(a['role'] == 'Exploration' for a in actions), events=[])
    if source_blocks is None:
        result['status'] = 'base_source_unverified'
        return result
    source, ranges = source_blocks
    blocks = [{(p, n) for n in span} for p, spans in ranges.items() for span in spans]
    gold = set().union(*blocks)
    wanted = set(ranges)
    for a in eligible:
        for token in module.TOKEN.findall((a['command'] or '') + '\n' + (a['observation'] or '')):
            wanted.update(source.resolve(token, fetched_only=False))
    source.fetch(wanted)
    union = set()
    for a in eligible:
        event = dict(action=a['index'], status='observed' if a['observation'] is not None else 'missing_observation')
        if a['observation'] is not None:
            seen = module.visible_lines(a['command'] or '', a['observation'], source)
            union.update(seen)
            score = reference_line_score(seen, gold, blocks)
            raw = data['messages'][a['observation_message_index']].get('extra', {}).get('raw_output')
            candidates = module.visible_lines(a['command'] or '', '<output>\n' + raw + '\n</output>', source) if isinstance(raw, str) else None
            counts, errors = addressed_claims(module, source, a['command'] or '', a['observation'])
            event.update(S1_block=score['block_recall'], S1_line=score['line_recall'],
                         S2_outer=ratio(len(seen & candidates & gold), len(candidates & gold)) if candidates is not None else None,
                         S3_addressed_error=ratio(counts['incorrect'], counts['correct'] + counts['incorrect']),
                         S3_adjudication=ratio(counts['correct'] + counts['incorrect'], counts['supported_claims']),
                         score=score, claims=counts, claim_errors=errors,
                         outer_candidate_reference_lines=len(candidates & gold) if candidates is not None else None,
                         observation_tokens=len(tokenizer.encode(a['observation'], add_special_tokens=False).ids),
                         tool_interval_seconds=a['tool_interval_seconds'])
        result['events'].append(event)
    result.update(status='partial_readonly_prefix', union_score=reference_line_score(union, gold, blocks),
                  values={name: mean(e.get(name) for e in result['events']) for name in SEARCH},
                  observation_tokens_per_request=mean(e.get('observation_tokens') for e in result['events']),
                  tool_seconds_per_request=mean(e.get('tool_interval_seconds') for e in result['events']))
    return result


def summarize_run(rows):
    metrics = list(rows[0]['values'])
    cohort = object_sha(sorted(r['instance_id'] for r in rows))
    result = dict(study=rows[0]['study'], arm=rows[0]['arm'], method=rows[0]['method'], n=len(rows), cohort=cohort,
                  values={}, measured_tasks={}, search_tasks=sum(r['values'].get('S1_block') is not None for r in rows),
                  search_requests=sum(r['search']['eligible_requests'] for r in rows),
                  total_search_requests=sum(r['search']['all_search_requests'] for r in rows),
                  prefix_stop_counts=dict(sum((Counter(r['search']['audit']) for r in rows), Counter())),
                  claims=dict(sum((Counter(e.get('claims', {})) for r in rows for e in r['search']['events']), Counter())),
                  exit_statuses=dict(Counter(r['exit_status'] for r in rows)),
                  config_fingerprints=sorted({r['config_fingerprint'] for r in rows}))
    for key in metrics:
        vals = [r['values'].get(key) for r in rows]
        result['values'][key] = mean(vals)
        result['measured_tasks'][key] = sum(v is not None for v in vals)
    if 'resolution.rate' in metrics and result['measured_tasks']['resolution.rate'] != len(rows):
        result['values']['resolution.rate'] = None
    result['diagnostics'] = {k: mean(r['diagnostics'].get(k) for r in rows) for k in rows[0]['diagnostics']}
    result['failure_counts'] = dict(trajectories=len(rows),
        resolved=sum(r['values'].get('resolution.rate') or 0 for r in rows),
        resolution_measured=sum(r['values'].get('resolution.rate') is not None for r in rows),
        timeout=sum(r['values'].get('termination.timeout') or 0 for r in rows),
        context=sum(r['values'].get('termination.context') or 0 for r in rows),
        termination_measured=sum(r['values'].get('termination.timeout') is not None for r in rows),
        regression=sum(r['values'].get('regression.task_rate') or 0 for r in rows),
        regression_measured=sum(r['values'].get('regression.task_rate') is not None for r in rows),
        **{'tool_'+k: sum(r['values'].get('tool.'+k) or 0 for r in rows) for k in ['success','failure','missing','excluded']})
    return result


def summarize_methods(runs):
    groups = defaultdict(list)
    for run in runs:
        groups[(run['method'], run['cohort'])].append(run)
    summary = []
    for (name, cohort), rr in groups.items():
        note = 'one observed run; repeat SD undefined'
        if name == 'PUSH-fresh-controls':
            note = 'Nominal PUSH controls across different frozen runtimes/environments; descriptive between-run SD, NOT strict identical-runtime repetitions.'
        elif len(rr) > 1 and name.startswith('PUSH+Edit-'):
            note = 'Same candidate version and task cohort; repeat adds shared read-only Python cache preparation. Keep this environment deviation visible.'
        elif len(rr) > 1:
            note = 'Sample SD across per-run task means; consult the study protocol for runtime and sampling comparability.'
        summary.append(dict(method=name, cohort=cohort, tasks_per_run=rr[0]['n'], runs=len(rr), note=note,
                            failure_counts={k: sum(r['failure_counts'][k] for r in rr) for k in rr[0].get('failure_counts', {})},
                            members=[r['study'] + '/' + r['arm'] for r in rr],
                            values={k: repetition_stats([r['values'][k] for r in rr]) for k in rr[0]['values']},
                            measured_tasks={k: [r['measured_tasks'][k] for r in rr] for k in rr[0]['values']},
                            search_tasks=[r['search_tasks'] for r in rr]))
    return summary


def paired_runs(groups):
    result = []
    for (study, arm), rows in groups.items():
        comparator = 'QAT/B' if study == 'Original100' else 'PUSH' if study == 'QAT-alpha20' and arm not in ('B','PUSH') else 'B'
        if arm == comparator or (study, comparator) not in groups:
            continue
        base = {r['instance_id']: r for r in groups[(study, comparator)]}
        common = [r for r in rows if r['instance_id'] in base]
        values = {}
        for key in rows[0]['values']:
            pairs = [(base[r['instance_id']]['values'].get(key), r['values'].get(key)) for r in common]
            pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
            values[key] = dict(n=len(pairs), baseline=mean(a for a, b in pairs), candidate=mean(b for a, b in pairs),
                               difference=mean(b-a for a, b in pairs))
        result.append(dict(study=study, baseline=comparator, candidate=arm, paired_tasks=len(common), values=values))
    return result


def csv_write(path, rows):
    with Path(path).open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def render_phase(output, summary, runs, model_family='qat'):
    def cell(s, scale=1):
        if s['mean'] is None:
            return 'NA'
        return f"{s['mean']*scale:,.2f}" + (f" ± {s['sd']*scale:,.2f}" if s['sd'] is not None else '')
    esc=lambda x:html.escape(str(x))
    for s in summary:
        if set(REPORT_KEYS)-s['values'].keys():
            raise ValueError('incomplete scorecard: '+s['method'])
    model_label = model_family.upper()
    parts=['<!doctype html><html lang="ko"><meta charset="utf-8"><title>'+model_label+' 전체 평가표</title>',
           '<style>body{font:15px/1.6 system-ui;margin:32px;color:#172638}table{border-collapse:collapse;margin:14px 0}th,td{border:1px solid #ddd;padding:6px 9px;text-align:right;white-space:nowrap}th{background:#edf2f7}th:first-child,td:first-child{text-align:left}section{overflow-x:auto}small{color:#536477}</style>',
           '<h1>'+model_label+' 전체 평가표 · '+REPORT_SCHEMA+'</h1>',
           '<p>S = 첫 수정 시도 전의 모든 행동. S1 = 그 구간의 실제 출력에서 정확한 참조 줄을 한 줄 이상 보여 준 참조 블록 / 전체 참조 블록. 같은 블록의 중복 노출은 한 번만 센다. 줄 노출률도 누적 집합으로 계산한다. 질의 선택은 Search 과정의 일부이며 질의를 같게 강제하지 않는다. 예전 요청별 평균/짧은 read-only prefix 값과 다른 지표다.</p>',
           f'<p>{model_label} {sum(r["n"] for r in runs):,}개, {len(runs)}개 실행 조건. 코호트 분리. 문제별 값→실행 평균→반복 평균±표본 표준편차. 실행 1회는 SD 미정의. 첫 행동부터 수정이면 S 비용/노출은 0. 수정 없이 종료하면 종료까지 S로 포함하고 미진입 횟수를 따로 기록한다.</p>',
           '<p><a href="scorecard.csv">기본 평가표 CSV</a> · <a href="summary.csv">모든 지표 CSV</a> · <a href="summary.json">분모 포함 JSON</a> · <a href="run_summary.csv">실행별 값</a> · <a href="phase_costs.csv">S/E/V 비용</a> · <a href="paired.csv">같은 실험의 대조군 대비 차이</a> · <a href="report-contract.json">고정 출력 명세</a> · <a href="validation.json">검수</a> · <a href="command-totals.csv">명령 누적 건수</a> · <a href="command-outcomes.jsonl">호출별 근거</a> · <a href="verification-totals.csv">V 분자·분모와 실제 검사 수</a> · <a href="verification-events.jsonl">V 이벤트별 근거·누락 사유</a></p>']
    for cohort in dict.fromkeys(s['cohort'] for s in summary):
        cohort_rows=[s for s in summary if s['cohort']==cohort]
        parts.append(f'<h2>{cohort_rows[0]["tasks_per_run"]}문제 코호트</h2>')
        for title,columns in REPORT_PANELS:
            parts.append('<h3>'+esc(title)+'</h3><section><table><tr>'+''.join('<th>'+esc(x)+'</th>' for x in ['방법','실행 수']+[label for _,label,_ in columns])+'</tr>')
            for s in cohort_rows:
                parts.append('<tr><td>'+esc(s['method'])+'</td><td>'+str(s['runs'])+'</td>')
                for key,label,scale in columns:
                    counts=s['measured_tasks'][key]
                    text=cell(s['values'][key],scale)
                    coverage='/'.join(map(str,counts))
                    if key=='S_first_hit_calls' or any(n!=s['tasks_per_run'] for n in counts):
                        text+=f' [n={coverage}]'
                    parts.append('<td data-metric="'+esc(key)+'" title="실행별 측정 문제 수: '+esc(coverage)+'">'+esc(text)+'</td>')
                parts.append('</tr>')
            parts.append('</table></section>')
        parts.append('<h3>누적 실패 건수 / 판정 분모</h3><table><tr><th>방법</th><th>Tool 실패 / 판정 호출</th><th>Tool 근거 누락</th><th>Timeout / 종료 기록</th><th>Context 초과 / 종료 기록</th><th>회귀 문제 / P2P 판정 문제</th><th>전체 문제 실행</th></tr>')
        for s in cohort_rows:
            c = s.get('failure_counts', {})
            if not c:
                continue
            cells = [s['method'], f"{c.get('tool_failure',0)}/{c.get('tool_failure',0)+c.get('tool_success',0)}",
                     c.get('tool_missing',0), f"{c.get('timeout',0)}/{c.get('termination_measured',0)}",
                     f"{c.get('context',0)}/{c.get('termination_measured',0)}",
                     f"{c.get('regression',0)}/{c.get('regression_measured',0)}", c.get('trajectories',0)]
            parts.append('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>')
        parts.append('</table>')
    parts.append('<p>Tool failure = 명시적 비0 종료 또는 편집 변경 없음 / 판정 가능한 호출. 실패 테스트·grep 미매칭도 포함하며 도구 오사용률이 아니다. 편집 상태 근거가 없으면 성공으로 채우지 않는다. 비율은 문제별 비율의 평균이며 누적 건수의 비율과 다를 수 있다. Timeout/Context는 전체 과제의 최종 종료 상태로 판정한다. 회귀는 최종 공식 P2P 판정이고, 빈 패치·적용 실패·보고서 없음·P2P 0건은 NA다. V1~V4의 독립 public panel 지표와 구분한다.</p>')
    parts.append('<p>명령 결과는 bash 호출당 1건이다. 종료 0·비0·판정 불가·미실행·결과 없는 제출의 합은 전체 호출 수다. 비0에는 테스트 실패나 grep 미매칭도 포함되며 인터페이스 오사용과 같지 않다. 편집은 변경 없음 또는 관측된 비0 종료이면 실패, 변경 있음과 종료0이 함께 확인되면 성공이다. 판정 근거가 모자라면 누락으로 남긴다. 시도 수는 성공·실패·누락 수의 합이다. 원본 판정 사유와 명령 파싱 불가는 근거 파일에 남긴다. 편집기 실패가 없는 BASE를 편집 품질 100%로 해석하지 않는다. 표는 문제당 평균±반복 SD이고 누적 건수와 원본 근거도 별도 제공한다.</p>')
    parts.append('<p>V1~V4는 같은 코드 쌍에 묶인 증거만 측정한다. 과거 준비 색인은 V3가 아니며 최종 공식 점수는 V1/V2 기준을 대신하지 않는다. V4는 raw 진단과 최종 observation의 ID·버전·상태 일치율이며 상세 진단 전달률은 별도 근거 파일에 있다. 선택/실행/완료 test ID 수와 native 실행 단위를 분리한다. V 단계 비용은 자동 테스트 job의 실행 비용과 다르다. NA에는 이벤트별 누락 사유를 보존한다.</p>')
    parts.append('<p>* 첫 참조까지 호출은 도달한 문제의 조건부 평균이며 미도달은 0으로 넣지 않는다. 참조 도달 문제 비율과 n을 함께 본다. 입력 토큰은 매 호출의 전체 prompt를 합친 누적 사용량이다. 도구 출력은 observation 토큰, 모델 생성은 completion 토큰, 최대 문맥은 문제별 최대 prompt 토큰이다. 이 네 값은 서로 대체할 수 없다.</p>')
    parts.extend(['<h2>단계 경계와 해석</h2>',
                  '<p>기존 공통 판정기 post_edit_reads.interrupts_version으로 첫 실제 대상 수정 시도를 찾는다. 실패한 수정도 경계를 닫으며, 수정용 보조 스크립트 준비와 git diff/status 조회만으로 닫지 않는다. 수정과 조회가 같은 응답에 묶이면 그 응답은 S에 포함하지 않는다. 이후 실제 수정 시도는 E, 나머지 행동은 제출까지 V다. V에는 재검색·재조회·복구가 포함되므로 테스트 명령만의 비용과 다르다. 혼합 응답의 공유 모델 비용은 Mixed에 보존한다.</p>',
                  '<p>관측 시간은 로그에 있는 모델/도구 interval 합이다. 초기 생성·취소 등의 미기록 구간은 0으로 확정하지 않고 unmeasured_intervals로 보존한다. 완전한 단계 wall time으로 부르지 않는다. 호출·출력 토큰·누적 입력의 단계별 합을 원래 전체 비용과 검수한다.</p>',
                  '<p>첫 수정 전 전체 구간의 참조 노출을 계산하되 명령 판정이 불확실한 경우와 누락 observation 수를 boundary-audit.json에 보존했다. 모델 질의 선택은 서로 달라도 과정 성능을 비교할 수 있다. 다만 수정 이후에만 작동하는 α의 S1 차이를 α가 Search를 개선했다는 근거로 사용하지 않는다. 함수 본문 보완 등 Search 자체를 바꾸는 후보는 별도다.</p>',
                  '<p>반복 수와 실행 구성은 runs.json 및 summary.json의 members/note에 기록한다. 같은 이름의 방법도 런타임·환경이 같다는 뜻은 아니므로 원 실험 프로토콜을 함께 확인한다. 질의/출력/시작 메시지가 동일한 동일 문제 prefix인지 별도 감사에 기록한다.</p>',
                  '<p>모든 기본 보고서에 S 주요 지표, S 호출/시간과 전체 호출/시간/context를 함께 출력한다. 기본 열이 사라지면 생성에 실패하도록 검증한다. 기존 S2/S3의 부분 검사나 E/V 독립 테스트 품질 지표는 availability.json에 측정 한계를 보존한다. 이 전체 비용 비교만으로 성공률 유지가 입증되는 것은 아니다.</p></html>'])
    (output/'report.html').write_text(''.join(parts))


def render(output, summary, runs):
    esc = lambda x: html.escape(str(x))
    def cell(s, percent=False):
        if s['mean'] is None:
            return 'NA'
        scale = 100 if percent else 1
        return f"{s['mean']*scale:,.2f}" + (f" ± {s['sd']*scale:,.2f}" if s['sd'] is not None else '') + ('%' if percent else '')
    parts = ['<!doctype html><html lang="ko"><meta charset="utf-8"><title>QAT S/E/V local_v2 audit</title>',
             '<style>body{font:15px/1.6 system-ui;margin:32px;color:#192331}table{border-collapse:collapse;margin:20px 0}th,td{border:1px solid #ddd;padding:6px 10px;text-align:right}th:first-child,td:first-child{text-align:left}th{background:#eef2f6}details{margin:12px 0}</style>',
             '<h1>QAT 주요 버전 평가 · local_v2</h1>',
             '<p>3,040개 원본 trajectory, 36개 실행 조건. QAT만 포함. 20/100문제 분리. 평균±표본 표준편차는 각 실행의 문제별 평균 간 통계이며 n=1의 SD는 미정의다. GPU shard는 반복이 아니다.</p>',
             '<p><a href="summary.csv">방법별 평균/SD</a> · <a href="summary.json">측정 분모 포함 JSON</a> · <a href="run_summary.csv">실행별 값</a> · <a href="stage_costs.csv">S/E/V 및 잔여 활동 비용</a> · <a href="paired.json">같은 study의 대응 차이</a> · <a href="availability.json">미측정 근거</a> · <a href="validation.json">검수</a> · <a href="provenance.json">원본 해시</a></p>',
             '<p><b>품질 평가 범위:</b> S1은 기존 정적 read-only prefix 정책을 통과한 Search 요청만 계산했다. 요청 평균→문제 평균→실행 평균 순서다. 각 방법이 실제 선택한 요청이 달라 인과 비교가 아니다. 모든 칸은 지원 parser 범위에 한정된다. S2 outer는 이미 가공된 stdout→최종 observation 보존율만 측정한다. S3은 주소가 명시된 줄만 판정하므로 완전한 소스 오류율이 아니다. 파이프 입력의 줄 번호·잘린 끝줄은 판정 불가로 남긴다. S1=0은 유효한 참조가 있으나 미적중, NA는 요청/분모/증거 없음이다.</p>',
             '<p><b>E/V:</b> 기존 중간 전이 로그에 독립 before/after 상태·검사 oracle·raw 실패 근거가 부족하여 새 E1–E5/E+, V1–V4의 전체 코호트 값은 미측정이다. 최종 공식 P2P와 해결률을 대신 넣지 않았다. 별도 CPU/BF16 fixture 결과도 QAT 점수에 합산하지 않았다.</p>']
    for n in [100, 20]:
        rows = [s for s in summary if s['tasks_per_run'] == n]
        parts.append(f'<h2>{n}문제 코호트</h2><table><tr>' + ''.join('<th>'+x+'</th>' for x in ['방법', '실행 수', 'S1 block/request', 'S1 line/request', 'S 측정 문제/실행', '전체 시간(s)', '전체 호출', '누적 입력 토큰', '최대 문맥 토큰']) + '</tr>')
        for s in rows:
            cells = [s['method'], s['runs'], cell(s['values']['S1_block'], True), cell(s['values']['S1_line'], True), '/'.join(map(str,s['search_tasks'])),
                     *[cell(s['values'][k]) for k in ['elapsed_seconds','calls','prompt_tokens','peak_prompt_tokens']]]
            parts.append('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>')
        parts.append('</table><details><summary>S2/S3 부분 측정과 Search 요청 직접 비용</summary><table><tr>'+''.join('<th>'+x+'</th>' for x in ['방법','outer 보존율','주소 명시 줄 오류율','주소 명시 줄 판정률','출력 토큰/요청','도구 interval(s)/요청'])+'</tr>')
        for s in rows:
            cells=[s['method'], *[cell(s['values'][k],True) for k in ['S2_outer','S3_addressed_error','S3_adjudication']], *[cell(s['values'][k]) for k in ['S_observation_tokens_per_request','S_tool_seconds_per_request']]]
            parts.append('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>')
        parts.append('</table></details>')
    parts.append('<h2>반복 비교의 조건</h2><ul>')
    for s in summary:
        if s['runs'] > 1:
            parts.append('<li>'+esc(s['method'])+': '+esc(s['note'])+'</li>')
    parts.append('</ul><p>PUSH-original은 초기 tool_first 설정, fresh controls는 후속 optional 설정과 런타임 차이가 있어 합치지 않았다. fresh controls의 SD는 동일 버전 반복의 불확실성으로 해석할 수 없다. Edit v10/v13은 각각 2회뿐이며 안정성/통계적 유의성 확정 자료가 아니다.</p>')
    parts.append('<p>사용량 로그가 없는 경우를 0으로 대체하지 않았다. fresh PUSH 10회 중 입력/최대 문맥은 1회에서 99/100, 다른 1회에서 98/100만 판정 가능하다. Edit v13의 두 번째 실행 입력/최대 문맥은 99/100이다. 해당 평균/SD는 관측 가능한 사용량에 조건부이며 모든 원래 분모는 summary.json에 보존했다. 시간·호출 수는 모두 100/100이다.</p>')
    parts.append('<h2>단계 비용 회계</h2><p>stage_costs.csv에는 Exploration(S), Editing(E), Verification(V), Mixed, Other, Unknown을 모두 보존했다. 기존 관측 분류기에서 귀속한 전체 trajectory 비용이지 고정 상태의 국소 효과가 아니다. 자동 Verification 출력은 실제 전달된 action의 observation에 포함될 수 있다. V action 시간은 비동기 검사 전체 경과시간이 아니며, 모델 interval 합계는 누락된 초기/취소 시간을 대체하지 않는다. 호출·출력 토큰의 역할별 합과 전체 값 일치를 검수했다. 출력 토큰, 누적 입력 토큰, 최대 문맥은 서로 다른 비용이다.</p>')
    parts.append('<h2>새 품질 지표의 미측정 근거</h2><table><tr><th>지표</th><th>사유</th></tr>')
    for key, reason in UNAVAILABLE.items():
        parts.append('<tr><td>'+esc(key)+'</td><td>'+esc(reason)+'</td></tr>')
    parts.append('</table></html>')
    (output / 'report.html').write_text(''.join(parts))


def write_scorecard(output, summary, groups):
    write(output/'report-contract.json',scorecard_contract())
    failure_totals = [dict(method=s['method'], cohort=s['cohort'], **s['failure_counts']) for s in summary]
    write(output/'failure-totals.json', failure_totals)
    csv_write(output/'failure-totals.csv', failure_totals)
    csv_write(output/'scorecard.csv',[dict(method=s['method'],tasks_per_run=s['tasks_per_run'],runs=s['runs'],note=s['note'],
        **{k+'_'+stat:s['values'][k][stat] for k in REPORT_KEYS for stat in ['mean','sd','measured_runs']},
        **{k+'_measured_tasks':'/'.join(map(str,s['measured_tasks'][k])) for k in REPORT_KEYS}) for s in summary])
    pairs=paired_runs(groups)
    if pairs:
        csv_write(output/'paired.csv',[dict(study=p['study'],baseline=p['baseline'],candidate=p['candidate'],paired_tasks=p['paired_tasks'],
            **{k+'_'+stat:p['values'][k][stat] for k in REPORT_KEYS for stat in ['n','baseline','candidate','difference']}) for p in pairs])


def add_command_outcomes(row, data, actions=None, inputs=None):
    reuse_edit = actions is None
    if actions is None:
        # Only action/observation linkage is reused. No phase/cost values are replaced.
        _, actions, _ = process.extract_trial(data, repo='')
    result = command_outcomes.measure(data, actions)
    if len(result['events']) != row['values']['calls']:
        raise ValueError('stored call count differs from command evidence')
    row['command_outcomes'] = result
    for key in command_outcomes.LEGACY_METRIC_KEYS:
        row['values'].pop(key, None)
    row['values'].update(result['values'])
    if not reuse_edit:
        add_edit_applications(row, data, actions, inputs)
    elif 'edit_applications' not in row:
        # A repo-free command replay cannot reconstruct product-edit intent.
        # Retain stored judgments; older reports without them stay unmeasured.
        row['edit_applications'] = []
        row.setdefault('diagnostics', {})['edit_reuse_missing'] = True
        row['values'].update({key: None for key in ('edit.attempts','edit.success','edit.failure','edit.missing')})
    if reuse_edit:
        stored = {e['action'] for e in row['edit_applications']}
        if any(set(e['command_names']) & {'edit','create'} and e['action_index'] not in stored for e in result['events']):
            raise ValueError('SWE-agent edit classification changed; recompute with --catalog, not --from-measurements')
    add_failure_metrics(row)


def add_edit_applications(row, data, actions, inputs=None):
    """Join captured states to native actions; never infer failure from text."""
    source = Path(row['source_path'])
    # run_experiment uses run/<task>; historical studies use runs/<arm>/<task>.
    # Both producers capture the same states, but only the latter has an arm.
    if source.parents[1].name == 'run':
        folder = source.parents[2] / 'audit' / row['instance_id']
    else:
        folder = source.parents[3] / 'audit' / source.parents[1].name / row['instance_id']
    audit_path = folder / 'events.jsonl'
    groups = [i for i, m in enumerate(data['messages']) if m.get('extra', {}).get('actions')]
    pairs = {}
    if audit_path.exists():
        if inputs is not None: inputs[str(audit_path)] = sha(audit_path)
        audit = [json.loads(line) for line in audit_path.read_text().splitlines()]
        if len(audit) != len(groups) + 1:
            raise ValueError('snapshot/action alignment mismatch: ' + str(source))
        states = []
        for event in audit:
            if 'error' in event:
                states.append(None)
                continue
            path = folder / (event['state_sha256'] + '.json')
            if sha(path) != event['state_sha256']: raise ValueError('snapshot changed: ' + str(path))
            if inputs is not None: inputs[str(path)] = event['state_sha256']
            states.append(read(path))
        pairs = {mi: states[n:n+2] for n, mi in enumerate(groups)}
    events = []
    for action in actions:
        if not interrupts_version(action): continue
        mi = action['message_index']
        single = sum(a['message_index'] == mi for a in actions) == 1
        before, after = pairs.get(mi, (None, None)) if single else (None, None)
        event = edit_application_result(before, after, action['returncode'], edit_attempt=True)
        events.append(dict(action=action['index'], message_index=mi, single_action=single, **event))
    row['edit_applications'] = events
    row['values'].update({'edit.attempts': len(events),
        'edit.success': sum(e['failed'] is False for e in events),
        'edit.failure': sum(e['failed'] is True for e in events),
        'edit.missing': sum(e['failed'] is None for e in events)})


def edit_application_result(before, after, returncode, *, edit_attempt):
    """User-requested rule: an edit fails if unchanged OR exit code is nonzero.

    Use recorded repository snapshots only; never classify output text. The
    caller supplies edit intent independently of whether the operation changed
    files. Missing snapshots/codes are not fabricated as a zero/unchanged value.
    """
    changed = None
    if before is not None and after is not None and before['head'] == after['head']:
        changed = before['patch'] != after['patch']
    error = returncode != 0 if process.number(returncode) is not None else None
    failed = (True if changed is False or error is True else
              False if changed is True and error is False else None)
    return dict(changed=changed, error=error,
                failed=failed if edit_attempt is True else None, edit_attempt=edit_attempt)


def command_sources():
    return [Path(verification_metrics.__file__), Path(command_outcomes.__file__), Path(process.__file__),
            ROOT/'scripts/_evaluation/trajectory_diagnosis.py',
            *[ROOT/p for p in command_outcomes.CONTRACT_FILES]]


def write_command_reports(output, groups):
    totals = []
    grouped = defaultdict(list)
    with (output/'command-outcomes.jsonl').open('w') as stream:
        for rows in groups.values():
            cohort = object_sha(sorted(r['instance_id'] for r in rows))
            grouped[(rows[0]['method'], cohort)].extend(rows)
            for row in rows:
                identity = {k: row[k] for k in ['study', 'arm', 'method', 'instance_id', 'source_path', 'source_sha256']}
                for event in row['command_outcomes']['events']:
                    stream.write(json.dumps(dict(identity, **event), ensure_ascii=False, allow_nan=False)+'\n')
    for (method, cohort), rows in grouped.items():
        counts = {k: sum(r['values'][k] for r in rows) for k in command_outcomes.METRIC_KEYS}
        totals.append(dict(method=method, cohort=cohort, trajectories=len(rows),
                           runs=len({(r['study'], r['arm']) for r in rows}),
                           calls=sum(r['values']['calls'] for r in rows), **counts))
    write(output/'command-totals.json', totals)
    csv_write(output/'command-totals.csv', totals)


def reuse_measurements(source, output, verification_path=None, model_family='qat'):
    """Fast, hash-checked reaggregation; no source reconstruction or tokenization."""
    source=source.resolve()
    parent_validation=read(source/'validation.json')
    parent_family = parent_validation.get('model_family', 'qat' if parent_validation.get('QAT_only') else None)
    if parent_family != model_family or not parent_validation.get('historical_inputs_unchanged') or parent_validation.get('accounting_failures'):
        raise ValueError('source report did not pass model-family/provenance/accounting validation')
    paths=[source/'task_metrics.jsonl',source/'validation.json',source/'provenance.json',Path(__file__),ROOT/'docs/metrics-catalog.md', *command_sources()]
    inputs={str(p.resolve()):sha(p) for p in paths}
    evidence = verification_metrics.Evidence(verification_path, inputs) if verification_path else None
    groups=defaultdict(list)
    report_paths = {}
    identities,hashes=set(),set()
    with (output/'task_metrics.jsonl').open('w') as f:
        for line in (source/'task_metrics.jsonl').read_text().splitlines():
            row=json.loads(line)
            identity=(row['study'],row['arm'],row['instance_id'])
            if identity in identities or row['source_sha256'] in hashes:
                raise ValueError('duplicate task/run or trajectory')
            identities.add(identity);hashes.add(row['source_sha256'])
            if sha(row['source_path'])!=row['source_sha256']:
                raise ValueError('original trajectory changed: '+row['source_path'])
            inputs[row['source_path']]=row['source_sha256']
            data = read(row['source_path'])
            validate_model_family(data, model_family)
            add_command_outcomes(row, data, inputs=inputs)
            add_regression_metrics(row, data, inputs, report_paths)
            verification_metrics.attach(row, evidence)
            add_report_metrics(row)
            f.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n')
            groups[(row['study'],row['arm'])].append(row)
    if evidence:
        evidence.validate_used()
    runs,summary=write_reports(output,groups,'phase_v1')
    render_phase(output,summary,runs,model_family)
    changed=[p for p,h in inputs.items() if sha(p)!=h]
    validation=dict(schema=REPORT_SCHEMA,trajectories=len(identities),runs=len(runs),method_cohort_groups=len(summary),
        model_family=model_family,QAT_only=model_family=='qat',
        historical_inputs_unchanged=not changed,changed_inputs=changed,accounting_failures=[],
        inherited_measurement_validation=str(source/'validation.json'),all_required_metrics_present=True,
        no_new_model_or_test_runs=True,aggregation='per-run task means; sample SD across runs; no cohort/shard pooling')
    write(output/'validation.json',validation)
    write(output/'provenance.json',dict(inputs=inputs,argv=sys.argv,source_measurements=str(source),schema=REPORT_SCHEMA))
    frozen=output/'analysis-source';frozen.mkdir()
    shutil.copy2(__file__,frozen/Path(__file__).name)
    for p in command_sources():
        target=frozen/p.relative_to(ROOT);target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(p,target)
    write(output/'progress.json',dict(status='complete',completed=len(identities),total=len(identities)))
    print(json.dumps(validation),flush=True)
    if changed:
        raise ValueError('historical inputs changed')


def write_verification_reports(output, groups):
    records, totals = [], []
    scopes = {r.get('verification', {}).get('reference_scope') for rows in groups.values() for r in rows}
    if len(scopes - {None}) > 1:
        raise ValueError('mixed verification reference scopes; use separate reports')
    for (study, arm), rows in groups.items():
        events = []
        for row in rows:
            for event in row.get('verification', {}).get('events', []):
                records.append(dict(study=study, arm=arm, instance_id=row['instance_id'],
                                    source_sha256=row['source_sha256'], **event))
                events.append(event)
        counts = dict(study=study, arm=arm, tasks=len(rows), events=len(events), reference_scope=next(iter(scopes - {None}), None),
                      measured_tasks=sum(bool(r.get('verification', {}).get('events')) for r in rows))
        for key in verification_metrics.KEYS:
            measured = [e['metrics'][key] for e in events if e['metrics'][key]['value'] is not None]
            counts[key + '.numerator'] = sum(m['numerator'] for m in measured)
            counts[key + '.denominator'] = sum(m['denominator'] for m in measured)
            counts[key + '.measured_events'] = len(measured)
        for key in ['selected_ids','native_units','executed_ids','completed_ids','reference_executed_ids',
                    'warnings','adjudicable_warnings','patch_hit','negative_patch_false_alarm','diagnostics_missing',
                    'current_timed_out','current_seconds','before_seconds']:
            values = [e['audit'][key] for e in events if e['audit'][key] is not None]
            counts[key] = sum(values) if values else None
            counts[key + '.measured_events'] = len(values)
        counts['V4.details_numerator'] = sum(e['details']['numerator'] for e in events)
        counts['V4.details_denominator'] = sum(e['details']['denominator'] for e in events)
        counts['current_states'] = dict(Counter(e['audit']['current_state'] for e in events))
        totals.append(counts)
    (output/'verification-events.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False, allow_nan=False)+'\n' for r in records))
    write(output/'verification-totals.json', totals)
    csv_write(output/'verification-totals.csv', totals)


def write_failure_analysis(output, groups):
    """Count the requested outcome/termination partition without changing metrics."""
    buckets = defaultdict(list)
    cases = []
    for rows in groups.values():
        cohort = object_sha(sorted(r['instance_id'] for r in rows))
        for row in rows:
            if 'failure_analysis' not in row:
                raise ValueError('failure diagnostic absent: ' + row['instance_id'])
            buckets[(row['method'], cohort)].append(row)
            cases.append(dict(**{k: row[k] for k in ('study', 'arm', 'method', 'instance_id', 'source_path', 'source_sha256')},
                              resolution=row['values'].get('resolution.rate'),
                              cohort=cohort, recovery=row.get('recovery_audit'),
                              patch_sha256=row['resolution']['patch_sha256'], **row['failure_analysis']))
    methods = []
    for (method, cohort), rows in buckets.items():
        counts = Counter(r['failure_analysis']['outcome'] for r in rows)
        crossed = Counter((r['failure_analysis']['outcome'], r['failure_analysis']['termination']) for r in rows)
        if sum(counts.values()) != len(rows) or set(counts) - OUTCOME_LABELS.keys():
            raise ValueError('final outcome partition is not exhaustive')
        if set(t for _, t in crossed) - TERMINATION_LABELS.keys():
            raise ValueError('termination partition is not exhaustive')
        methods.append(dict(method=method, cohort=cohort, trajectories=len(rows),
                            counts={k: counts[k] for k in OUTCOME_LABELS},
                            matrix={k: {t: crossed[(k, t)] for t in TERMINATION_LABELS} for k in OUTCOME_LABELS},
                            resolution_missing=sum(r['values'].get('resolution.rate') is None for r in rows)))
    transitions, pair_buckets = [], defaultdict(list)
    for pair in paired_runs(groups):
        base = {r['instance_id']: r for r in groups[(pair['study'], pair['baseline'])]}
        candidate = groups[(pair['study'], pair['candidate'])]
        cohort = object_sha(sorted(r['instance_id'] for r in candidate if r['instance_id'] in base))
        for current in candidate:
            if current['instance_id'] not in base:
                continue
            before = base[current['instance_id']]
            b, c = before['values'].get('resolution.rate'), current['values'].get('resolution.rate')
            change = ('ungraded' if b is None or c is None else
                      {(1, 1): 'both_resolved', (1, 0): 'base_only',
                       (0, 1): 'candidate_only', (0, 0): 'both_unresolved'}[(b, c)])
            item = dict(study=pair['study'], instance_id=current['instance_id'],
                        baseline=before['method'], candidate=current['method'], transition=change,
                        base_outcome=before['failure_analysis']['outcome'],
                        candidate_outcome=current['failure_analysis']['outcome'],
                        base_termination=before['failure_analysis']['termination'],
                        candidate_termination=current['failure_analysis']['termination'],
                        base_source=before['source_path'], candidate_source=current['source_path'])
            transitions.append(item)
            pair_buckets[(before['method'], current['method'], cohort)].append(item)
    paired = []
    for (base, candidate, cohort), rows in pair_buckets.items():
        losses = [r for r in rows if r['transition'] == 'base_only']
        gains = [r for r in rows if r['transition'] == 'candidate_only']
        paired.append(dict(baseline=base, candidate=candidate, cohort=cohort, pairs=len(rows),
                           counts=dict(Counter(r['transition'] for r in rows)),
                           loss_outcomes=dict(Counter(r['candidate_outcome'] for r in losses)),
                           loss_terminations=dict(Counter(r['candidate_termination'] for r in losses)),
                           gain_base_outcomes=dict(Counter(r['base_outcome'] for r in gains)),
                           gain_base_terminations=dict(Counter(r['base_termination'] for r in gains))))
    result = dict(schema='failure_partition_v1', methods=methods, paired=paired,
                  outcomes=OUTCOME_LABELS, terminations=TERMINATION_LABELS,
                  unit='one task execution; repeated tasks remain repeats, not independent issues',
                  interpretation='Two distinct axes; no precedence-based cause assignment. F2P/P2P are official verdicts and can include unobserved tests. Command edit application success is not issue resolution.')
    write(output/'failure-analysis.json', result)
    patterns = repeated_failure_patterns(pair_buckets)
    write(output/'failure-repeat-patterns.json', patterns)
    recovery = []
    for m in methods:
        for termination in ('context', 'timeout', 'other'):
            rows = [r for r in cases if r['method'] == m['method'] and r['cohort'] == m['cohort']
                    and r['termination'] == termination and r.get('recovery') is not None]
            if rows:
                recovery.append(dict(method=m['method'], cohort=m['cohort'], termination=termination,
                    executions=len(rows), resolved=sum(r['resolution'] == 1 for r in rows),
                    empty_patches=sum(r['recovery']['empty_patch'] for r in rows),
                    **{key: sum(r['recovery'].get(key) is True for r in rows)
                       for key in ('autosubmitted', 'terminal_patch_matches', 'final_mapping_matches',
                                   'captured_patch_matches', 'native_patch_matches')}))
    write(output/'patch-recovery-audit.json', dict(summary=recovery,
        cases=[r for r in cases if r.get('recovery') is not None],
        interpretation='Runtime recovery of the current final workspace, not a selected earlier patch. Empty patches remain unresolved; no new model or test runs.'))
    for filename, rows in [('failure-cases.jsonl', cases), ('failure-transitions.jsonl', transitions)]:
        (output/filename).write_text(''.join(json.dumps(r, ensure_ascii=False, allow_nan=False)+'\n' for r in rows))
    csv_write(output/'failure-analysis.csv', [dict(method=m['method'], cohort=m['cohort'],
              outcome=o, termination=t, count=count) for m in methods for o, cells in m['matrix'].items() for t, count in cells.items()])
    esc = lambda x: html.escape(str(x))
    parts = ['<!doctype html><html lang="ko"><meta charset="utf-8"><title>Base–PUSH 실패 분석</title>',
             '<style>body{font:15px/1.6 system-ui;margin:32px}table{border-collapse:collapse;margin:16px 0}th,td{border:1px solid #ccc;padding:6px 10px;text-align:right}th:first-child,td:first-child{text-align:left}</style>',
             '<h1>최종 결과 × 실행 종료 상태</h1><p>각 실행은 하나의 결과와 하나의 종료 상태에만 속한다. 종료 상태는 실패 원인의 인과 판정이 아니다. F2P/P2P는 공식 테스트 판정이며 미관측 테스트가 실패에 포함될 수 있다. 명령 수준의 수정 적용 성공과 이슈 해결은 구분한다.</p>',
             '<p><a href="failure-analysis.json">집계·짝 비교 JSON</a> · <a href="failure-analysis.csv">교차표 CSV</a> · <a href="failure-cases.jsonl">문제별 근거</a> · <a href="failure-transitions.jsonl">같은 문제·반복의 전환</a></p>']
    parts.append('<p><a href="patch-recovery-audit.json">복구 패치 채점 연결 감사</a> · <a href="failure-repeat-patterns.json">문제별 반복 실패 패턴</a></p>')
    for m in methods:
        parts.append('<h2>'+esc(m['method'])+' · '+str(m['trajectories'])+'회 실행</h2><table><tr>'+''.join('<th>'+esc(x)+'</th>' for x in ['최종 결과', *TERMINATION_LABELS.values(), '합계'])+'</tr>')
        for key, label in OUTCOME_LABELS.items():
            parts.append('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in [label, *m['matrix'][key].values(), m['counts'][key]])+'</tr>')
        parts.append('</table>')
    for p in patterns:
        parts.append('<h2>'+esc(p['baseline'])+' / '+esc(p['candidate'])+' 문제별 반복</h2>'
                     '<p>각 칸은 반복 순서의 결과. 1=해결, 0=미해결, ?=채점 없음. 성공 횟수 차이는 인과적 효과의 판정이 아니다.</p>'
                     '<table><tr><th>문제</th><th>Base 결과</th><th>PUSH 결과</th><th>성공 횟수 차이</th><th>PUSH 미해결 종료</th></tr>')
        for r in sorted(p['issues'], key=lambda r: (r['delta'] if r['delta'] is not None else 0, r['instance_id'])):
            values = [r['instance_id'], r['base_sequence'], r['candidate_sequence'], r['delta'], r['candidate_failure_terminations']]
            parts.append('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in values)+'</tr>')
        parts.append('</table>')
    parts.append('</html>')
    (output/'failure-analysis.html').write_text(''.join(parts))


def repeated_failure_patterns(pair_buckets):
    """Descriptive issue-level repetition counts from existing final verdicts."""
    results = []
    labels = ['both_always_resolved', 'both_never_resolved', 'candidate_more_resolved',
              'baseline_more_resolved', 'equal_mixed', 'ungraded']
    for (base, candidate, cohort), rows in pair_buckets.items():
        issues = defaultdict(list)
        for row in rows:
            issues[row['instance_id']].append(row)
        items = []
        studies = sorted({r['study'] for r in rows})
        for iid, repeated in sorted(issues.items()):
            repeated.sort(key=lambda r: r['study'])
            observed = [r['study'] for r in repeated]
            if len(observed) != len(set(observed)) or observed != studies:
                raise ValueError('incomplete or duplicate paired repetitions: ' + iid)
            sequences = []
            for side in ('base', 'candidate'):
                sequences.append(''.join('?' if r['transition'] == 'ungraded' else
                                         '1' if r[side+'_outcome'] == 'resolved' else '0' for r in repeated))
            b, c = sequences
            n, nb, nc = len(repeated), b.count('1'), c.count('1')
            pattern = ('ungraded' if '?' in b+c else 'both_always_resolved' if nb == nc == n
                       else 'both_never_resolved' if nb == nc == 0 else 'candidate_more_resolved' if nc > nb
                       else 'baseline_more_resolved' if nb > nc else 'equal_mixed')
            item = dict(instance_id=iid, repetitions=n, studies=studies, pattern=pattern,
                        base_sequence=b, candidate_sequence=c,
                        base_resolved=nb if '?' not in b else None,
                        candidate_resolved=nc if '?' not in c else None,
                        delta=nc-nb if '?' not in b+c else None)
            for side in ('base', 'candidate'):
                failed = [r for r in repeated if r[side+'_outcome'] != 'resolved']
                item[side+'_failure_outcomes'] = dict(Counter(r[side+'_outcome'] for r in failed))
                item[side+'_failure_terminations'] = dict(Counter(r[side+'_termination'] for r in failed))
                item[side+'_sources'] = [r[side+'_source'] for r in repeated]
            items.append(item)
        counts = Counter(r['pattern'] for r in items)
        result = dict(baseline=base, candidate=candidate, cohort=cohort, studies=studies,
                      issue_count=len(items), counts={k: counts[k] for k in labels}, issues=items)
        for side in ('base', 'candidate'):
            result[side+'_success_histogram'] = dict(sorted(Counter(r[side+'_resolved'] for r in items
                                                         if r[side+'_resolved'] is not None).items()))
        results.append(result)
    return results


def write_reports(output, groups, scope):
    write_failure_analysis(output, groups)
    write_verification_reports(output, groups)
    write_command_reports(output, groups)
    runs = [summarize_run(rows) for rows in groups.values()]
    summary = summarize_methods(runs)
    write(output/'runs.json', runs)
    write(output/'summary.json', summary)
    write(output/'paired.json', paired_runs(groups))
    write(output/'availability.json', dict(schema=scope, S1='cumulative exact base-reference exposure before first attempted edit' if scope=='phase_v1' else 'partial observed read-only prefix requests, NOT matched-input replay', full_cohort_unmeasured=UNAVAILABLE,
                                               verification=dict(schema=verification_metrics.SCHEMA, evidence='optional --verification-evidence; absent artifacts remain NA', audit='verification-events.jsonl', denominators='verification-totals.json'),
                                               no_new_model_or_tests=True, historical_final_outcomes_not_substituted=True))
    csv_write(output/'run_summary.csv', [dict(study=r['study'],arm=r['arm'],method=r['method'],n=r['n'],search_tasks=r['search_tasks'],search_requests=r['search_requests'],**r['values']) for r in runs])
    csv_write(output/'summary.csv', [dict(method=s['method'],tasks_per_run=s['tasks_per_run'],runs=s['runs'],note=s['note'],
                                             **{k+'_'+stat:v[stat] for k,v in s['values'].items() for stat in ['mean','sd','measured_runs']}) for s in summary])
    csv_write(output/'stage_costs.csv', [dict(method=s['method'],tasks_per_run=s['tasks_per_run'],runs=s['runs'],role=role,
                                                **{k+'_'+stat:s['values'][role+'.'+k][stat] for k in ['calls','observation_tokens','model_interval_seconds','tool_interval_seconds','prompt_tokens'] for stat in ['mean','sd']}) for s in summary for role in ROLES])
    if scope=='phase_v1':
        csv_write(output/'phase_costs.csv',[dict(method=s['method'],tasks_per_run=s['tasks_per_run'],runs=s['runs'],phase=phase,
            **{key+'_'+stat:s['values'][f'phase.{phase}.{key}'][stat] for key in ['calls','observation_tokens','prompt_tokens','completion_tokens','measured_seconds','unmeasured_intervals'] for stat in ['mean','sd']}) for s in summary for phase in ['S','E','V','Mixed']])
        write(output/'boundary-audit.json',[dict(study=r['study'],arm=r['arm'],n=r['n'],audit=r['prefix_stop_counts']) for r in runs])
        comparisons=[]
        for (study,arm), rows in groups.items():
            base_arm='QAT/PUSH' if study=='Original100' else 'PUSH' if study=='QAT-alpha20' else 'B'
            if arm==base_arm or (study,base_arm) not in groups:
                continue
            base={r['instance_id']:r for r in groups[(study,base_arm)]}
            compared=[r for r in rows if r['instance_id'] in base]
            comparisons.append(dict(study=study,baseline=base_arm,candidate=arm,n=len(compared),
                **{'same_'+k:sum(r['prefix_identity'][k]==base[r['instance_id']]['prefix_identity'][k] for r in compared) for k in ['initial_messages','commands','commands_and_outputs']}))
        write(output/'prefix-comparisons.json',comparisons)
    if scope == "phase_v1":
        write_scorecard(output, summary, groups)
    return runs, summary


def status_inventory(root, inputs):
    """Read assigned tasks independently of observed/graded trajectories."""
    def load(path):
        inputs[str(path)] = sha(path)
        return read(path)

    native = (root / 'tasks.json').is_file()
    if native:
        tasks = load(root / 'tasks.json')
        groups = {(root.name, 'run'): []}
        paths = sorted((root / 'run').glob('*/*.traj.json'))
        manifest = root / 'grading/catalog.json'
        if manifest.exists():
            records = explicit_catalog(manifest, inputs)
            if {Path(r['source_path']) for r in records} != set(paths):
                raise ValueError('sealed catalog differs from run trajectories: ' + str(root))
        else:
            records = [dict(instance_id=p.parent.name, source_path=str(p), source_sha256=sha(p)) for p in paths]
        groups[(root.name, 'run')] = records
    else:
        protocol = load(root / 'protocol.json')
        tasks = [load(root / 'public' / (iid + '.json')) for iid in protocol['task_ids']]
        if [t['instance_id'] for t in tasks] != protocol['task_ids']:
            raise ValueError('public task identity differs from protocol: ' + str(root))
        groups = {(f"{protocol['study_prefix']}-r{i}", arm): []
                  for i in range(1, protocol['repetitions'] + 1) for arm in protocol['arms']}
        for record in explicit_catalog(root / 'catalog.json', inputs):
            key = record['study'], record['arm']
            if key not in groups:
                raise ValueError('catalog group absent from protocol: ' + str(key))
            groups[key].append(record)
        paths = set((root / 'runs').glob('*/*/*.traj.json'))
        if paths != {Path(r['source_path']) for rows in groups.values() for r in rows}:
            raise ValueError('sealed catalog differs from run trajectories: ' + str(root))
    by_id = {t['instance_id']: t for t in tasks}
    if not tasks or len(by_id) != len(tasks):
        raise ValueError('empty or duplicate assigned tasks: ' + str(root))
    for records in groups.values():
        ids = [r['instance_id'] for r in records]
        if len(ids) != len(set(ids)) or set(ids) - by_id.keys():
            raise ValueError('duplicate or unassigned trajectory: ' + str(root))
        for record in records:
            source = Path(record['source_path'])
            if not source.is_relative_to(root) or source.parent.name != record['instance_id']:
                raise ValueError('trajectory identity/path mismatch: ' + str(source))
            inputs[str(source)] = record['source_sha256']
    return groups, by_id


def status_settings(config):
    """Compare merged settings, excluding only runner-generated locations."""
    config = json.loads(json.dumps(config))
    for key in ('edit_audit_dir', 'output_path'):
        config.get('agent', {}).pop(key, None)
    config.get('model', {}).get('model_kwargs', {}).pop('api_base', None)
    config.get('environment', {}).pop('run_args', None)
    return config


def status_differences(before, after, prefix=''):
    if isinstance(before, dict) and isinstance(after, dict):
        return [path for key in sorted(before.keys() | after.keys())
                for path in status_differences(before.get(key), after.get(key), prefix + key + '.')]
    return [prefix.rstrip('.')] if before != after else []


def status_version(root, compare_configs, inputs):
    """Snapshot equality is bounded to captured files, never a result label."""
    import yaml

    def load(path):
        inputs[str(path)] = sha(path)
        return yaml.safe_load(path.read_text())

    def files(directory):
        paths = directory.rglob('*') if directory.is_dir() else [directory]
        return [p for p in paths if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc']

    frozen = root / 'frozen'
    if not (root / 'experiment.yaml').is_file():
        protocol = read(root / 'protocol.json')
        return dict(snapshot=None, comparisons=[], context=protocol.get('context'),
                    workers=protocol.get('workers_per_gpu'), note='legacy snapshot layout; current-code/config equality not assessed')
    experiment = load(root / 'experiment.yaml')
    saved = load(root / 'agent.yaml')
    server_file = root / 'server.yaml'
    server = load(server_file) if server_file.is_file() else {}
    captured = {str(p.relative_to(frozen)): sha(p) for p in files(frozen)}
    for relative, digest in captured.items():
        inputs[str(frozen / relative)] = digest
    workspace = Path(experiment.get('workspace', ROOT))
    live = {str(p.relative_to(workspace)): sha(p)
            for source in experiment.get('snapshot', ()) for p in files(workspace / source)}
    differences = sorted(k for k in captured if captured[k] != live.get(k))
    added = sorted(live.keys() - captured.keys())
    comparisons = []
    for path in compare_configs:
        from run_experiment import active_settings, configured_runs, load_experiment, merge_native, path as experiment_path

        current = load_experiment(path, load=load)
        current_workspace = (experiment_path(current['workspace'], workspace=path.resolve().parent)
                             if 'workspace' in current else ROOT)
        if 'runs' in current:
            options = configured_runs(current, current_workspace)
            current = next((entry for entry in options
                            if experiment_path(entry['output'], workspace=current_workspace) == root), None)
            if current is None:
                raise ValueError(f'{path}: no run entry for {root}')
        current = active_settings(current)
        recorded = active_settings(experiment)
        merged = merge_native(current, current_workspace)
        if current.get('context_limit'):
            merged.setdefault('environment', {}).setdefault('env', {})['ACI_CONTEXT_LIMIT'] = str(current['context_limit'])
        changes = status_differences(status_settings(saved), status_settings(merged))
        server_config = (current.get('server') or {}).get('config')
        current_server = (load(experiment_path(server_config, workspace=current_workspace)) if server_config else {})
        saved_server = {k: v for k, v in server.items() if k not in ('host', 'port')}
        current_server = {k: v for k, v in current_server.items() if k not in ('host', 'port')}
        changes += status_differences(saved_server, current_server, 'server.')
        for name in ('workers', 'snapshot', 'mounts', 'docker_args', 'index', 'data', 'grading', 'batch_env'):
            changes += status_differences(recorded.get(name), current.get(name), 'experiment.' + name + '.')
        for name in ('args', 'model', 'executable', 'command', 'env', 'api_base'):
            changes += status_differences((experiment.get('server') or {}).get(name),
                                          (current.get('server') or {}).get(name), 'server.' + name + '.')
        comparisons.append(dict(path=str(path), differences=changes))
    context = server.get('max-model-len')
    args = (experiment.get('server') or {}).get('args', [])
    for i, arg in enumerate(args):
        if arg == '--max-model-len':
            context = int(args[i + 1])
        elif arg.startswith('--max-model-len='):
            context = int(arg.split('=', 1)[1])
    context = experiment.get('context_limit', context)
    return dict(snapshot=object_sha(captured) if captured else None, snapshot_files=len(captured), current_code_differences=differences,
                current_code_additions=added,
                saved_settings=object_sha(status_settings(saved)), comparisons=comparisons,
                context=context, workers=experiment.get('workers', 1))


def inspect_run(root, model_family='qat', compare_configs=(), *, model_name=None):
    """Canonical read-only status; never pool different runs or task cohorts."""
    root = Path(root).resolve()
    inputs, report_paths = {}, {}
    groups, tasks = status_inventory(root, inputs)
    version = status_version(root, compare_configs, inputs)
    summaries = []
    for (study, arm), records in groups.items():
        rows, profiles = [], {}
        for record in records:
            data = read(record['source_path'])
            validate_model_family(data, model_family, model_name=model_name)
            config = data['info']['config']
            costs, actions, _ = process.extract_trial(data, tasks[record['instance_id']]['repo'])
            model = config['model']
            profile = dict(model=model['model_name'], sampling={k: v for k, v in model.get('model_kwargs', {}).items() if k != 'api_base'},
                           seconds=config['agent'].get('wall_time_limit_seconds'),
                           env=config['environment'].get('env', {}), interpreter=config['environment'].get('interpreter'),
                           system_template=object_sha(config['agent'].get('system_template')))
            fingerprint = object_sha(profile)
            profiles[fingerprint] = profile
            row = dict(record, study=study, arm=arm, method=root.name, config_fingerprint=fingerprint,
                       exit_status=costs['exit_status'], values={k: costs.get(k) for k in COSTS}, diagnostics={},
                       search=dict(eligible_requests=0, all_search_requests=0, audit={}, events=[]))
            add_command_outcomes(row, data, actions, inputs)
            if costs['exit_status']:
                add_regression_metrics(row, data, inputs, report_paths)
            else:
                # A running trajectory with no submission is not a final empty patch.
                row['values'].update({'resolution.rate': None, 'resolution.measured_fraction': 0,
                                      'regression.task_rate': None, 'regression.test_rate': None})
            rows.append(row)
        summary = summarize_run(rows) if rows else None
        missing = sorted(tasks.keys() - {r['instance_id'] for r in records})
        if summary and missing:
            summary['values']['resolution.rate'] = None
        summaries.append(dict(study=study, arm=arm, planned=len(tasks), recorded=len(rows),
                              cohort=object_sha(sorted(tasks)), missing=missing, summary=summary, profiles=profiles))
    # Refuse a mixed snapshot if a live run or grade changed during this read.
    for path, digest in inputs.items():
        if sha(Path(path)) != digest:
            raise ValueError('input changed during status read; retry: ' + path)
    return dict(path=str(root), version=version, groups=summaries)


def print_run_status(result):
    print('\nRUN ' + result['path'])
    version = result['version']
    if 'note' in version:
        print('  version: ' + version['note'])
    else:
        changes = version['current_code_differences']
        snapshot = version['snapshot'][:12] if version['snapshot'] else 'absent'
        print(f"  frozen snapshot={snapshot} ({version['snapshot_files']} files); "
              f"saved settings={version['saved_settings'][:12]}; captured files changed/missing={len(changes)}; "
              f"additional current files={len(version['current_code_additions'])}")
        for path in changes:
            print('    changed/missing: ' + path)
        for path in version['current_code_additions']:
            print('    added: ' + path)
        for comparison in version['comparisons']:
            print('  current config ' + comparison['path'] + ': ' +
                  (', '.join(comparison['differences']) or 'saved settings match (task selection is separate)'))
    print(f"  context={version['context']}; workers{' per GPU' if 'note' in version else ''}={version['workers']}")
    for group in result['groups']:
        summary = group['summary']
        print(f"  {group['study']}/{group['arm']}: trajectories={group['recorded']}/{group['planned']}; cohort={group['cohort'][:12]}")
        if summary:
            count, values = summary['failure_counts'], summary['values']
            rate = values['resolution.rate']
            print(f"    resolved={count['resolved']}/{group['planned']}; verdicts={count['resolution_measured']}/{group['planned']}; "
                  + ('resolution=NA (incomplete)' if rate is None else f'resolution={100 * rate:.2f}%'))
            print('    exits=' + json.dumps({k or 'not_finished': v for k, v in summary['exit_statuses'].items()}, sort_keys=True))
            print('    observed task means: ' + '; '.join(f'{k}={values[k]:.2f} (n={summary["measured_tasks"][k]})'
                  if values[k] is not None else f'{k}=NA' for k in COSTS if k != 'observation_tokens'))
            print('    edits total: ' + '; '.join(f'{k}={values["edit."+k] * group["recorded"]:.0f}'
                  for k in ('attempts', 'success', 'failure', 'missing')))
            for digest, profile in group['profiles'].items():
                env = profile['env']
                print(f"    runtime={digest[:12]}; model={profile['model']}; seconds={profile['seconds']}; seed={profile['sampling'].get('seed')}; "
                      + '; '.join(f'{k}={env.get(k, "unset")}' for k in ('ACI_CHECKED_EDIT', 'ACI_NODE_EDIT', 'ACI_EDIT_DIFF', 'ACI_EDIT_READBACK', 'ACI_OUTPUT_CHARS')))
        if group['missing']:
            print('    missing trajectories: ' + ', '.join(group['missing']))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--status', type=Path, nargs='+', help='Read-only status for explicit native or sealed historical run directories')
    ap.add_argument('--compare-config', type=Path, action='append', default=[], help='With --status: compare current merged experiment settings to saved settings')
    ap.add_argument('--success-config', type=Path, help='With --output: save repeated success rate, pass@k, and paired comparisons from a native-run YAML manifest')
    ap.add_argument('--base-cache', type=Path)
    ap.add_argument('--catalog', type=Path, help='Sealed explicit trajectory manifest; replaces the historical catalog')
    ap.add_argument('--tasks', type=Path, help='Evaluator task JSON for an explicit catalog; never passed to the agent')
    ap.add_argument('--model-family', choices=MODEL_NAMES, default='qat',
                    help='Expected saved model; bf16 requires an explicit catalog or validated BF16 measurements')
    ap.add_argument('--model-name', help='Expected model ID for status or repeated success, overriding --model-family')
    ap.add_argument('--tokenizer', type=Path, help='Optional tokenizer.json for repeated success token breakdown')
    ap.add_argument('--run-root', type=Path, help='Base directory for relative runs in --success-config')
    ap.add_argument('--from-measurements',type=Path,help='Validated phase_v1 directory; rebuild every default table without replay/tokenization')
    ap.add_argument('--verification-evidence', type=Path, help='Hash-bound before/current test reports, independent panel, trace and final observation')
    ap.add_argument('--scope', choices=['local_v2','phase_v1'], default='phase_v1')
    args = ap.parse_args()
    if args.status:
        if args.success_config or args.base_cache or args.catalog or args.tasks or args.from_measurements or args.verification_evidence or args.tokenizer or args.run_root or args.scope != 'phase_v1':
            ap.error('--status cannot be combined with report-generation options')
        roots = [p.resolve() for p in args.status]
        if len(roots) != len(set(roots)):
            ap.error('duplicate --status run directory')
        results = [inspect_run(p, args.model_family, args.compare_config, model_name=args.model_name) for p in roots]
        print('Read-only canonical status. Runs/cohorts remain separate; snapshot equality does not establish an unrun configuration\'s performance.')
        for result in results:
            print_run_status(result)
        return
    if args.compare_config:
        ap.error('--compare-config requires --status')
    if args.success_config:
        if args.base_cache or args.catalog or args.tasks or args.from_measurements or args.verification_evidence or args.scope != 'phase_v1':
            ap.error('--success-config cannot be combined with phase-report options')
        from _evaluation.repeated_success import write_report
        write_report(sys.modules[__name__], args.success_config, args.output, args.model_family,
                     model_name=args.model_name, tokenizer_path=args.tokenizer, run_root=args.run_root)
        return
    if args.model_name or args.tokenizer or args.run_root:
        ap.error('--model-name, --tokenizer and --run-root require --status or --success-config')
    if args.from_measurements and args.scope!='phase_v1':
        ap.error('--from-measurements requires phase_v1')
    if bool(args.catalog) != bool(args.tasks):
        ap.error('--catalog and --tasks must be supplied together')
    if args.from_measurements and args.catalog:
        ap.error('--from-measurements cannot be combined with --catalog')
    if args.model_family == 'bf16' and (args.scope != 'phase_v1' or not (args.catalog or args.from_measurements)):
        ap.error('BF16 historical analysis requires phase_v1 and an explicit catalog or validated measurements')
    if not args.from_measurements and args.base_cache is None:
        ap.error('--base-cache is required when computing new measurements')
    args.output.mkdir(parents=True, exist_ok=False)
    if args.from_measurements:
        reuse_measurements(args.from_measurements,args.output,args.verification_evidence,args.model_family)
        return
    sys.path.insert(0, str(ROOT / 'studies/cpu-evidence/tools'))
    import cpu_localization as parser
    from tokenizers import Tokenizer
    token_path = ROOT / 'models' / MODEL_NAMES[args.model_family].split('/')[-1] / 'tokenizer.json'
    tokenizer = Tokenizer.from_file(str(token_path))
    tasks_path = args.tasks or ROOT / 'results/qat-verification-v14-100-20261109/data/evaluator.json'
    tasks = {t['instance_id']: t for t in read(tasks_path)}
    legacy = Path('/data/Taeyoung/Agentproof-aci-pilot/experiments/E03-aci-sue/src/localization_metrics.py')
    sources_paths = [Path(__file__), Path(process.__file__), ROOT/'scripts/_evaluation/trajectory_diagnosis.py', Path(parser.__file__), legacy, token_path, tasks_path, ROOT/'scripts/_evaluation/post_edit_reads.py', ROOT/'docs/metrics-catalog.md', *command_sources()]
    inputs = {str(p.resolve()): sha(p) for p in sources_paths}
    evidence = verification_metrics.Evidence(args.verification_evidence, inputs) if args.verification_evidence else None
    records = explicit_catalog(args.catalog, inputs) if args.catalog else catalog(inputs)
    cached = {} if args.catalog else cost_cache(inputs)
    if set(r['instance_id'] for r in records) - tasks.keys():
        raise ValueError('catalog contains tasks absent from evaluator data')
    module, sources = prepare_sources(tasks, args.output, legacy, args.base_cache)
    groups = defaultdict(list)
    report_paths = {}
    mismatches, failures = [], []
    with (args.output / 'task_metrics.jsonl').open('w') as stream:
        for i, item in enumerate(records):
            path = Path(item['source_path'])
            assert sha(path) == item['source_sha256'], str(path)
            inputs[str(path)] = item['source_sha256']
            data = read(path)
            config = data['info']['config']
            validate_model_family(data, args.model_family)
            previous = cached.get(item['source_sha256'])
            current, actions, responses = process.extract_trial(data, tasks[item['instance_id']]['repo'], tokenizer=None if previous else tokenizer)
            if previous and (current['calls'] != previous['calls'] or current['prompt_tokens'] != previous['prompt_tokens']):
                mismatches.append(dict(source_path=str(path), old_calls=previous['calls'], new_calls=current['calls']))
            costs = previous or current
            search = (phase_search_metrics(actions,responses,module,sources[item['instance_id']],tokenizer) if args.scope=='phase_v1'
                      else search_metrics(data, actions, module, sources[item['instance_id']], parser, tokenizer))
            values = {k: costs.get(k) for k in COSTS}
            values.update({k: search.get('values', {}).get(k) for k in SEARCH})
            values.update(S_observation_tokens_per_request=search.get('observation_tokens_per_request'), S_tool_seconds_per_request=search.get('tool_seconds_per_request'))
            if args.scope == 'phase_v1':
                values.update(search['phase_costs'])
                for key in ['calls','observation_tokens','prompt_tokens','completion_tokens']:
                    parts=[values[f'phase.{phase}.{key}'] for phase in ['S','E','V','Mixed']]
                    if costs.get(key) is not None and sum(v or 0 for v in parts)!=costs[key]:
                        failures.append(dict(path=str(path),metric=key,reason='phase accounting mismatch'))
            for role in ROLES:
                for key in ['calls', 'observation_tokens', 'model_interval_seconds', 'tool_interval_seconds', 'prompt_tokens']:
                    values[role+'.'+key] = costs['roles'][role][key]
            for key in ['calls','observation_tokens']:
                if costs.get(key) is not None and sum(costs['roles'][role][key] or 0 for role in ROLES) != costs[key]:
                    failures.append(dict(path=str(path), metric=key, reason='role accounting mismatch'))
            model = config['model']
            kwargs = {k: v for k,v in model.get('model_kwargs',{}).items() if k not in {'api_base','api_key'}}
            fingerprint = object_sha(dict(model_name=model['model_name'], model_kwargs=kwargs,
                                          agent={k:v for k,v in config['agent'].items() if k != 'output_path'}, env=config['environment'].get('env',{})))
            edits = [a for a in actions if a['mutation_attempt'] and 'Editing' in a['roles']]
            known = [a for a in edits if a['returncode'] is not None]
            row = dict(study=item['study'], arm=item['arm'], method=item['method'], instance_id=item['instance_id'],
                       source_path=str(path), source_sha256=item['source_sha256'], config_fingerprint=fingerprint,
                       exit_status=current['exit_status'], search=search, values=values,
                       diagnostics=dict(edit_attempts=len(edits), edit_nonzero_rate=mean(int(a['returncode'] != 0) for a in known),
                                        background_result_messages=current['background_result_messages'],
                                        background_start_messages=current['background_start_messages'],
                                        syntax_text_calls=current['syntax_text_calls'], uncertain_calls=current['uncertain_calls']))
            add_command_outcomes(row, data, actions, inputs)
            add_regression_metrics(row, data, inputs, report_paths)
            verification_metrics.attach(row, evidence)
            if args.scope == 'phase_v1':
                first, action_phases, _ = phase_partition(actions,responses)
                prefix=[a for a in actions if action_phases[a['index']]=='S']
                row['prefix_identity']=dict(commands=object_sha([a['command'] for a in prefix]),
                    commands_and_outputs=object_sha([(a['command'],a['observation']) for a in prefix]),
                    initial_messages=object_sha([(m['role'],m.get('content')) for m in data['messages'][:2]]))
                add_report_metrics(row)
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False)+'\n')
            groups[(item['study'], item['arm'])].append(row)
            if (i+1) % 100 == 0:
                write(args.output/'progress.json', dict(completed=i+1,total=len(records),study=item['study'],arm=item['arm']))
                print(f'{i+1}/{len(records)} {item["study"]}/{item["arm"]}', flush=True)
    if evidence:
        evidence.validate_used()
    runs, summary = write_reports(args.output, groups, args.scope)
    changed = [p for p, h in inputs.items() if sha(p) != h]
    validation = dict(schema=REPORT_SCHEMA,trajectories=len(records), runs=len(runs), method_cohort_groups=len(summary),
                      model_family=args.model_family, QAT_only=args.model_family=='qat',
                      historical_inputs_unchanged=not changed, changed_inputs=changed, cost_comparison_mismatches=mismatches,
                      accounting_failures=failures, repeat_sd='sample SD of per-run task means; n=1 undefined',
                      no_GPU_or_recorded_commands_or_tests_executed=True)
    write(args.output/'validation.json', validation)
    write(args.output/'provenance.json', dict(inputs=inputs, argv=sys.argv, definitions=sha(ROOT/'docs/metrics-catalog.md')))
    frozen = args.output/'analysis-source'
    frozen.mkdir()
    for p in sources_paths[:5]:
        shutil.copy2(p, frozen/p.name)
    for p in command_sources():
        target=frozen/p.relative_to(ROOT);target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(p,target)
    if args.scope == 'phase_v1':
        render_phase(args.output,summary,runs,args.model_family)
    else:
        render(args.output,summary,runs)
    print(json.dumps(validation),flush=True)
    if changed or mismatches or failures:
        raise ValueError('validation failed')


if __name__ == '__main__':
    main()
