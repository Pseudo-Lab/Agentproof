#!/usr/bin/env python3
"""Offline Exploration / Editing / Verification evaluation of native mini traces.

Never executes recorded commands or changes agent inputs. The legacy shell/AST
classifier is reused; reference annotations are optional and checked by SHA256.
See docs/process-evaluation.md for definitions and limits.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import hashlib
import html
import importlib.metadata
import json
import math
from pathlib import Path
import re
import statistics
import sys
import warnings

from _evaluation.trajectory_diagnosis import classify, is_source, reference_line_score, SETUP

VERSION = '1.0'
ROLES = ['Exploration', 'Editing', 'Verification', 'Mixed', 'Other', 'Unknown']
ROLE_MAP = {'S': 'Exploration', 'U': 'Exploration', 'E': 'Editing',
            'V': 'Verification', 'O': 'Other', '?': 'Unknown'}
USAGE = ['prompt_tokens', 'completion_tokens', 'reasoning_tokens', 'cached_tokens']
BG_END = '[tests] end; the output of this command follows'
BG_START = '[tests] background run'


def read_json(path):
    return json.loads(Path(path).read_text())


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def total(values):
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def role_for(labels):
    labels = set(labels)
    if len(labels) > 1:
        labels.discard('Other')
    return next(iter(labels)) if len(labels) == 1 else ('Mixed' if labels else 'Unknown')


def action_role(command, repo, scripts):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        legacy = classify(command, repo, scripts)
    labels = {ROLE_MAP[x] for x in legacy['labels']}
    role = role_for(labels)
    subtype = None
    # Pure diff viewing is editing inspection, not a claim that a write occurred.
    if re.fullmatch(r'\s*git\s+(?:diff|status)\b[^\n;&|]*', command):
        labels, role, subtype = {'Editing'}, 'Editing', 'inspection'
    if role == 'Exploration':
        subtype = 'search' if legacy['labels'] == ['S'] else 'read' if legacy['labels'] == ['U'] else 'search_and_read'
    elif role == 'Editing' and subtype is None:
        subtype = 'preparation' if (legacy.get('writes') and
            not any(is_source(p, repo) for p in legacy['writes']) and
            any((scripts.get(p.removeprefix('/testbed/')) or {}).get('cats') == {'E'} for p in legacy['writes'])) else 'change_attempt'
    elif role == 'Verification':
        if re.search(r'\b(?:pip\d?|conda)\s+(?:install|create)|\buv\s+(?:pip|sync)', command):
            subtype = 'environment_setup'
        elif legacy.get('mutates'):
            subtype = 'preparation'
        elif re.search(r'\b(?:pytest|py\.test|unittest|runtests\.py)\b', command):
            subtype = 'test_runner'
        elif re.search(r'\b(?:py_compile|compileall)\b', command):
            subtype = 'syntax_check'
        else:
            subtype = 'script_or_build'
    return dict(role=role, roles=sorted(labels), subtype=subtype, legacy_role=legacy['cat'],
                legacy_labels=legacy['labels'], mutation_attempt=legacy.get('mutates', False),
                static_writes=legacy.get('writes', []), parse_error=legacy.get('parse_error', False),
                classification_uncertain=legacy.get('uncertain', False))


def observation_parts(text, tokenizer=None):
    """Use explicit runtime delimiters; token ownership uses full-string offsets.

    A truncated feedback block without its end marker is ambiguous, not silently
    counted as command output. No independent fragment-token sums are used.
    """
    kinds = ['CommandOutput'] * len(text)
    for match in re.finditer(r'</?(?:output|returncode)>|<returncode>[^<]*</returncode>', text):
        kinds[match.start():match.end()] = ['Formatting'] * (match.end() - match.start())
    # Include the return code value in formatting.
    for match in re.finditer(r'<returncode>.*?</returncode>', text, re.S):
        kinds[match.start():match.end()] = ['Formatting'] * (match.end() - match.start())
    for match in re.finditer(r'(?m)^\[tests\] (?:started in the background|no existing test file found)[^\n]*', text):
        kinds[match.start():match.end()] = ['VerificationFeedback'] * (match.end() - match.start())
    complete, partial = 0, 0
    for match in re.finditer(r'(?m)^\[tests\] background run[^\n]*', text):
        end = text.find(BG_END, match.end())
        if end < 0:
            end = text.find('</output>', match.end())
            end = len(text) if end < 0 else end
            kind = 'AmbiguousFeedback'; partial += 1
        else:
            end += len(BG_END); kind = 'VerificationFeedback'; complete += 1
        kinds[match.start():end] = [kind] * (end - match.start())
    chars = dict(Counter(kinds))
    tokens = None
    token_count = None
    if tokenizer is not None:
        encoding = tokenizer.encode(text, add_special_tokens=False)
        tokens = Counter()
        for start, end in encoding.offsets:
            owners = set(kinds[start:end])
            tokens[next(iter(owners)) if len(owners) == 1 else 'Boundary'] += 1
        token_count = len(encoding.ids)
        assert sum(tokens.values()) == token_count
        tokens = dict(tokens)
    assert sum(chars.values()) == len(text)
    statuses = []
    for header in re.findall(r'(?m)^\[tests\] background run[^\n]*', text):
        explicit = re.search(r'\bstatus=(passed|failed|unavailable|timeout)\b', header)
        if explicit:
            statuses.append({'passed': 'passes_reported', 'failed': 'failures_reported',
                             'unavailable': 'unavailable_reported', 'timeout': 'timeout_reported'}[explicit[1]])
            continue
        match = re.search(r'(\d+) passed, (\d+) failed', header)
        if not match:
            statuses.append('unparsed')
        elif 'stopped after' in header:
            statuses.append('timeout_reported')
        elif int(match[2]):
            statuses.append('failures_reported')
        elif int(match[1]):
            statuses.append('passes_reported')
        else:
            statuses.append('zero_tests_reported')
    return dict(chars=chars, tokens=tokens, total_tokens=token_count,
                complete_background_results=complete, partial_background_results=partial,
                background_statuses=statuses,
                starts=len(re.findall(r'(?m)^\[tests\] started in the background', text)),
                no_test_candidates=len(re.findall(r'(?m)^\[tests\] no existing test file found', text)))


def get_usage(message):
    response = message.get('extra', {}).get('response')
    usage = response.get('usage') if isinstance(response, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    completion_details = usage.get('completion_tokens_details') or {}
    prompt_details = usage.get('prompt_tokens_details') or {}
    return dict(prompt_tokens=number(usage.get('prompt_tokens')),
                completion_tokens=number(usage.get('completion_tokens')),
                reasoning_tokens=number(completion_details.get('reasoning_tokens')),
                cached_tokens=number(prompt_details.get('cached_tokens')))


def is_model_record(message):
    # mini stores invalid model responses and their usage on a user FormatError
    # message. Counting only assistant messages drops these genuine model costs.
    return message['role'] == 'assistant' or 'response' in (message.get('extra') or {})


def apply_action_annotations(actions, annotations, source_sha256):
    """Apply reviewed roles, leaving execution facts and original labels auditable."""
    seen = set()
    for row in annotations:
        index = row['index']
        if type(index) is not int or not 1 <= index <= len(actions) or index in seen:
            raise ValueError(f'invalid or duplicate annotation action index: {index}')
        seen.add(index)
        action = actions[index - 1]
        if not source_sha256 or row['source_sha256'] != source_sha256:
            raise ValueError('annotation trajectory hash mismatch')
        if not isinstance(action['command'], str) or hashlib.sha256(action['command'].encode()).hexdigest() != row['command_sha256']:
            raise ValueError('annotation command hash mismatch')
        for key in ['message_index', 'observation_message_index', 'response_index']:
            if row[key] != action[key]:
                raise ValueError(f'annotation identity mismatch: {key}')
        for key in ['role', 'roles', 'subtype']:
            if row['original_' + key] != action[key]:
                raise ValueError(f'annotation original classification mismatch: {key}')
        if row['decision'] not in {'confirmed', 'boundary_unresolved'}:
            raise ValueError('unsupported annotation decision')
        if row['decision'] == 'confirmed':
            roles = row['reviewed_roles']
            if (not isinstance(roles, list) or not roles or len(set(roles)) != len(roles)
                or set(roles) - (set(ROLES) - {'Mixed'}) or role_for(roles) != row['reviewed_role']
                or not (row['reviewed_subtype'] is None or isinstance(row['reviewed_subtype'], str))):
                raise ValueError('inconsistent annotation roles')
            action.update(role=row['reviewed_role'], roles=sorted(roles), subtype=row['reviewed_subtype'])
        # Do not infer actual production writes from a role correction. In
        # particular, helper-file writes remain distinct from source edits.
        action['classification_annotation'] = row


def extract_trial(data, repo, tokenizer=None, *, action_annotations=None, source_sha256=None):
    messages = data['messages']
    actions, responses, scripts = [], [], {}
    pending, pending_without_id = {}, []
    previous_timestamp = None
    seen, mutation_epoch = {}, 0
    unlinked_observations = []
    for mi, message in enumerate(messages):
        extra = message.get('extra') or {}
        ts = number(extra.get('timestamp'))
        if is_model_record(message):
            response_actions = []
            for call in extra.get('actions') or []:
                command = call.get('command')
                classification = action_role(command, repo, scripts) if isinstance(command, str) else dict(
                    role='Unknown', roles=['Unknown'], subtype=None, legacy_role='?', legacy_labels=[],
                    mutation_attempt=False, static_writes=[], parse_error=False, classification_uncertain=True)
                action = dict(index=len(actions) + 1, message_index=mi, response_index=len(responses),
                              tool_call_id=call.get('tool_call_id'), command=command,
                              **classification, observation_message_index=None, observation=None,
                              returncode=None, exception_info=None, observation_chars=None,
                              observation_tokens=None, raw_output_chars=None, observation_parts=None,
                              tool_interval_seconds=None, observed_in_later_response=False,
                              unchanged_repeat=False)
                actions.append(action); response_actions.append(action)
                if call.get('tool_call_id') is not None:
                    if call['tool_call_id'] in pending:
                        raise ValueError('duplicate pending tool_call_id')
                    pending[call['tool_call_id']] = action
                else:
                    pending_without_id.append(action)
            role = role_for(a['role'] for a in response_actions) if response_actions else 'Other'
            model_interval = ts - previous_timestamp if ts is not None and previous_timestamp is not None else None
            if model_interval is not None and model_interval < 0:
                raise ValueError('nonmonotonic message timestamps')
            control = message.get('content') if message['role'] != 'assistant' else None
            control_tokens = len(tokenizer.encode(control, add_special_tokens=False).ids) if tokenizer is not None and isinstance(control, str) else None
            responses.append(dict(index=len(responses), message_index=mi, role=role,
                                  action_indices=[a['index'] for a in response_actions], timestamp=ts,
                                  model_interval_seconds=model_interval, tool_interval_seconds=None,
                                  format_error=extra.get('interrupt_type') == 'FormatError',
                                  control_feedback=control,
                                  control_feedback_chars=len(control) if isinstance(control, str) else 0,
                                  control_feedback_tokens=control_tokens if control is not None else (0 if tokenizer else None),
                                  **get_usage(message)))
            if ts is None:
                # The next timestamp delta straddles an untimed error response;
                # do not assign all of it to the next successful activity.
                previous_timestamp = None
        elif message['role'] in {'tool', 'user'} and ('raw_output' in extra or 'tool_call_id' in message):
            if message.get('tool_call_id') is not None:
                action = pending.pop(message['tool_call_id'], None)
            else:
                action = pending_without_id.pop(0) if pending_without_id else None
            if action is None:
                unlinked_observations.append(mi)
            else:
                content = message.get('content')
                if not isinstance(content, str):
                    raise ValueError('only text observations are supported')
                parts = observation_parts(content, tokenizer)
                action.update(observation_message_index=mi, observation=content,
                              returncode=number(extra.get('returncode')),
                              exception_info=extra.get('exception_info'),
                              observation_chars=len(content), observation_tokens=parts['total_tokens'],
                              raw_output_chars=len(extra['raw_output']) if isinstance(extra.get('raw_output'), str) else None,
                              observation_parts=parts,
                              observed_in_later_response=any(is_model_record(m) for m in messages[mi+1:]),
                              syntax_error_text=bool(re.search(r'SyntaxError|IndentationError', content)),
                              setup_error_text=bool(SETUP.search(content)))
                # Plain reading of a patch artifact is edit inspection. This is
                # bound to an observed diff, not a filename-only assumption.
                if (action['role'] == 'Other' and isinstance(action['command'], str)
                    and re.fullmatch(r'\s*cat\s+[^\n;&|]+\s*', action['command'])
                    and re.search(r'(?m)^diff --git ', content)):
                    action.update(role='Editing', roles=['Editing'], subtype='inspection')
                response = responses[action['response_index']]
                if ts is not None and response['timestamp'] is not None:
                    interval = ts - response['timestamp']
                    if interval < 0:
                        raise ValueError('observation before its model response')
                    response['tool_interval_seconds'] = max(response['tool_interval_seconds'] or 0, interval)
                    if len(response['action_indices']) == 1:
                        action['tool_interval_seconds'] = interval
                key = (action['command'], hashlib.sha256(content.encode()).hexdigest())
                if action['mutation_attempt']:
                    mutation_epoch += 1
                action['unchanged_repeat'] = not action['mutation_attempt'] and seen.get(key) == mutation_epoch
                seen[key] = mutation_epoch
        if ts is not None:
            previous_timestamp = ts
    elapsed = next((number(m.get('extra', {}).get('elapsed_seconds')) for m in reversed(messages)
                    if m.get('extra', {}).get('elapsed_seconds') is not None), None)
    for action in actions:
        if action['observation'] is not None:
            action['observation_status'] = 'not_executed' if action['exception_info'] == 'action was not executed' else 'observed'
        elif (data.get('info', {}).get('exit_status') == 'Submitted'
              and action['response_index'] == len(responses) - 1
              and 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT' in (action['command'] or '')):
            action['observation_status'] = 'terminal_submit_without_tool_observation'
        else:
            action['observation_status'] = 'missing'
    if action_annotations is not None:
        apply_action_annotations(actions, action_annotations, source_sha256)
    # Observation-informed or reviewed roles can refine an action after its
    # response was parsed; reconcile ownership before aggregating model usage.
    for response in responses:
        response['role'] = role_for(actions[i-1]['role'] for i in response['action_indices']) if response['action_indices'] else 'Other'
    measured = sum((r['model_interval_seconds'] or 0) + (r['tool_interval_seconds'] or 0) for r in responses)
    residual = elapsed - measured if elapsed is not None else None
    if residual is not None and residual < -1:
        raise ValueError(f'attributed intervals exceed elapsed by {-residual} seconds')
    role_metrics = {}
    for role in ROLES:
        aa = [a for a in actions if a['role'] == role]
        rr = [r for r in responses if r['role'] == role]
        role_metrics[role] = dict(calls=len(aa), responses=len(rr),
            observation_chars=total([a['observation_chars'] for a in aa]+[r['control_feedback_chars'] for r in rr]) if aa or rr else 0,
            observation_tokens=(total([a['observation_tokens'] for a in aa]+[r['control_feedback_tokens'] for r in rr]) if aa or rr else 0) if tokenizer else None,
            observed_calls=sum(a['observation'] is not None for a in aa),
            nonzero_returncodes=sum(a['returncode'] not in (0, None) for a in aa),
            known_returncodes=sum(a['returncode'] is not None for a in aa),
            mutation_attempts=sum(a['mutation_attempt'] for a in aa),
            repeats=sum(a['unchanged_repeat'] for a in aa),
            model_interval_seconds=total(r['model_interval_seconds'] for r in rr) if rr else 0,
            tool_interval_seconds=total(r['tool_interval_seconds'] for r in rr) if rr else 0,
            **{k: total(r[k] for r in rr) if rr else 0 for k in USAGE})
    parts_chars, parts_tokens, bg_status = Counter(), Counter(), Counter()
    for a in actions:
        if a['observation_parts']:
            parts = a['observation_parts']
            parts_chars.update(parts['chars']); parts_tokens.update(parts['tokens'] or {})
            bg_status.update(parts['background_statuses'])
    parts_chars['ControlFeedback'] = sum(r['control_feedback_chars'] for r in responses)
    if tokenizer is not None:
        parts_tokens['ControlFeedback'] = sum(r['control_feedback_tokens'] or 0 for r in responses)
    trial = dict(calls=len(actions), responses=len(responses), elapsed_seconds=elapsed,
                 measured_interval_seconds=measured, unassigned_seconds=residual,
                 roles=role_metrics, observation_chars=sum(parts_chars.values()),
                 observation_tokens=sum(parts_tokens.values()) if tokenizer else None,
                 observation_parts_chars=dict(parts_chars), observation_parts_tokens=dict(parts_tokens) if tokenizer else None,
                 **{k: total(r[k] for r in responses) for k in USAGE},
                 usage_missing_responses={k: sum(r[k] is None for r in responses) for k in USAGE},
                 peak_prompt_tokens=max((r['prompt_tokens'] for r in responses if r['prompt_tokens'] is not None), default=None),
                 native_api_calls=data.get('info', {}).get('model_stats', {}).get('api_calls'),
                 format_error_responses=sum(r['format_error'] for r in responses),
                 exit_status=data.get('info', {}).get('exit_status'),
                 nonempty_submission=bool(data.get('info', {}).get('submission')),
                 missing_observations=sum(a['observation'] is None for a in actions),
                 observation_statuses=dict(Counter(a['observation_status'] for a in actions)),
                 unlinked_observation_messages=unlinked_observations,
                 background_status_messages=dict(bg_status),
                 background_start_messages=sum((a['observation_parts'] or {}).get('starts', 0) for a in actions),
                 background_result_messages=sum(bg_status.values()),
                 feedback_in_non_verification_calls=sum(bool((a['observation_parts'] or {}).get('background_statuses')) and a['role'] != 'Verification' for a in actions),
                 syntax_text_calls=sum(a.get('syntax_error_text', False) for a in actions),
                 setup_text_calls=sum(a.get('setup_error_text', False) for a in actions),
                 parse_error_calls=sum(a['parse_error'] for a in actions),
                 uncertain_calls=sum(a['classification_uncertain'] for a in actions))
    # Independent checks against raw messages, not against the role aggregates alone.
    native_responses = [m for m in messages if is_model_record(m)]
    checks = dict(action_count=trial['calls'] == sum(len(m.get('extra', {}).get('actions') or []) for m in native_responses),
                  response_count=trial['responses'] == len(native_responses),
                  role_calls=sum(r['calls'] for r in role_metrics.values()) == len(actions),
                  observation_characters=sum(parts_chars.values()) == (trial['observation_chars'] or 0),
                  observation_tokens=(sum(parts_tokens.values()) == (trial['observation_tokens'] or 0)) if tokenizer else None,
                  no_unlinked_observations=not unlinked_observations,
                  time_partition=elapsed is None or abs(measured + residual - elapsed) < 1e-6)
    for key in USAGE:
        checks[key] = total(get_usage(m)[key] for m in native_responses) == trial[key]
        checks['role_' + key] = trial[key] is None or sum(v[key] or 0 for v in role_metrics.values()) == trial[key]
    if any(v is False for v in checks.values()):
        raise ValueError(f'accounting mismatch: {checks}')
    trial['accounting'] = checks
    if action_annotations is not None:
        trial['classification_annotations'] = dict(
            reviewed=len(action_annotations),
            changed=sum(any(a[key] != a['classification_annotation']['original_' + key]
                            for key in ['role', 'roles', 'subtype'])
                        for a in actions if 'classification_annotation' in a),
            unresolved=sum(row['decision'] == 'boundary_unresolved' for row in action_annotations))
    return trial, actions, responses


def official_results(run):
    candidates = [(p, read_json(p)) for p in (run / 'evaluation').glob('*.json')]
    candidates = [(p, d) for p, d in candidates if isinstance(d, dict) and 'resolved_ids' in d]
    if len(candidates) > 1:
        raise ValueError(f'ambiguous official aggregate in {run}')
    if not candidates:
        return {}, {}
    path, agg = candidates[0]
    known = set().union(*(set(v) for k, v in agg.items() if k.endswith('_ids') and isinstance(v, list)))
    incomplete = set(agg.get('incomplete_ids', []))
    errors = set(agg.get('error_ids', []))
    rows = {iid: dict(resolved=(iid in agg['resolved_ids']) if iid not in incomplete | errors else None,
                     grading_error=iid in errors, grading_incomplete=iid in incomplete,
                     official_empty=iid in agg.get('empty_patch_ids', [])) for iid in known}
    hashes = {str(path.resolve()): sha256(path)}
    for p in sorted((run / 'evaluation' / 'logs').rglob('report.json')):
        report = read_json(p); hashes[str(p.resolve())] = sha256(p)
        for iid, item in report.items():
            if iid not in rows:
                raise ValueError(f'per-task grade missing from official aggregate: {iid}')
            rows[iid]['patch_applied'] = item.get('patch_successfully_applied')
            if isinstance(item.get('resolved'), bool) and rows[iid]['resolved'] is not None and item['resolved'] != rows[iid]['resolved']:
                raise ValueError(f'conflicting official grades: {iid}')
            status = item.get('tests_status') or {}
            for group, key in [('FAIL_TO_PASS', 'f2p_failures'), ('PASS_TO_PASS', 'p2p_failures')]:
                rows[iid][key] = status.get(group, {}).get('failure')
    return rows, hashes


def reference_annotations(directory):
    if directory is None:
        return {}, {}
    hashes = read_json(directory / 'input-sha256.json')
    rows = read_json(directory / 'trials.json')
    index = {}
    for row in rows:
        matches = [digest for p, digest in hashes.items() if Path(row['path']).as_posix().endswith(Path(p).as_posix())]
        if len(matches) != 1:
            raise ValueError(f'cannot bind reference annotations to input hash: {row["path"]}')
        index[matches[0]] = {k: row.get(k) for k in ['first_reference_line', 'reference_blocks_seen', 'reference_blocks_total', 'reference_before_edit']}
    provenance = {str((directory / name).resolve()): sha256(directory / name) for name in ['input-sha256.json', 'trials.json']}
    return index, provenance


def reference_exposure(module, source_blocks, actions, responses):
    """Reuse the validated legacy visibility extractor, with modern cost accounting."""
    if source_blocks is None:
        return dict(measurement_status='base_source_unverified')
    source, blocks = source_blocks
    gold = {(path, n) for path, spans in blocks.items() for span in spans for n in span}
    if not gold:
        return dict(measurement_status='no_supported_reference_lines')
    wanted = set(blocks)
    for action in actions:
        for token in module.TOKEN.findall((action['command'] or '') + '\n' + (action['observation'] or '')):
            wanted.update(source.resolve(token, fetched_only=False))
    source.fetch(wanted)
    first_edit = next((a['index'] for a in actions if a['mutation_attempt'] and 'Editing' in a['roles']), None)
    all_seen, before_edit, first, cumulative = set(), set(), None, 0
    for action in actions:
        seen = module.visible_lines(action['command'] or '', action['observation'] or '', source)
        all_seen.update(seen)
        if first_edit is None or action['index'] < first_edit:
            before_edit.update(seen)
        if first is None:
            cumulative += len(seen)
            hit = seen & gold
            if hit:
                first = dict(first_reference_line=action['index'], response_index=action['response_index'],
                             lines_to_locate=cumulative, reference_fraction_at_hit=len(hit)/len(seen),
                             reference_fraction_through_hit=len(hit)/cumulative)
    def blocks_seen(seen):
        return sum(any((path, n) in seen for n in span) for path, spans in blocks.items() for span in spans)
    result = dict(measurement_status='measured', located=first is not None,
                  first_detected_source_edit=first_edit, first_reference_line=None,
                  reference_before_edit=bool(before_edit & gold),
                  reference_files_seen=len({path for path, n in all_seen & gold}),
                  reference_files_total=len(blocks),
                  reference_blocks_seen=blocks_seen(all_seen),
                  reference_blocks_before_edit=blocks_seen(before_edit),
                  reference_blocks_total=sum(map(len, blocks.values())),
                  reference_lines_total=len(gold),
                  line_metrics=reference_line_score(all_seen, gold,
                      [{(path, n) for n in span} for path, spans in blocks.items() for span in spans]),
                  line_metric_scope='Unique exact base-source pairs across recorded observations; repeated lines count once here. First-hit lines_to_locate counts repeat exposure.')
    if first:
        result.update(first)
        charged = [r for r in responses if r['index'] <= first['response_index']]
        for key in USAGE:
            values = [r[key] for r in charged]
            result[key + '_to_locate'] = sum(values) if values and all(v is not None for v in values) else None
        parts = [r[key] for r in charged for key in ['model_interval_seconds', 'tool_interval_seconds']]
        result['measured_intervals_to_locate_seconds'] = sum(v for v in parts if v is not None)
        result['unmeasured_time_intervals_to_locate'] = sum(v is None for v in parts)
        result['time_scope'] = 'Completed response intervals through the hit response; includes sibling actions. Initial generation/cancellation gaps are not zero wall time.'
    return result


def aggregate(trials):
    groups = {}
    for label in dict.fromkeys(t['run'] for t in trials):
        rows = [t for t in trials if t['run'] == label]
        roles = {}
        for role in ROLES:
            roles[role] = {key: dict(total=total(t['roles'][role][key] for t in rows),
                                    mean_per_task=mean(t['roles'][role][key] for t in rows),
                                    measured_tasks=sum(t['roles'][role][key] is not None for t in rows))
                           for key in rows[0]['roles'][role]}
        groups[label] = dict(n=len(rows), graded=sum(t.get('resolved') is not None for t in rows),
            resolved=sum(t.get('resolved') is True for t in rows),
            exits=dict(Counter(t['exit_status'] for t in rows)), roles=roles,
            mean_elapsed_seconds=mean(t['elapsed_seconds'] for t in rows),
            mean_observation_tokens=mean(t['observation_tokens'] for t in rows),
            mean_prompt_tokens=mean(t['prompt_tokens'] for t in rows),
            mean_completion_tokens=mean(t['completion_tokens'] for t in rows),
            unassigned_seconds=total(t['unassigned_seconds'] for t in rows),
            missing_observations=sum(t['missing_observations'] for t in rows),
            observation_statuses=dict(sum((Counter(t['observation_statuses']) for t in rows), Counter())),
            usage_missing_responses=dict(sum((Counter(t['usage_missing_responses']) for t in rows), Counter())),
            format_error_responses=sum(t['format_error_responses'] for t in rows),
            native_api_calls=total(t['native_api_calls'] for t in rows),
            recorded_responses=sum(t['responses'] for t in rows),
            observation_parts_tokens=dict(sum((Counter(t['observation_parts_tokens'] or {}) for t in rows), Counter())),
            observation_parts_chars=dict(sum((Counter(t['observation_parts_chars']) for t in rows), Counter())),
            background_status_messages=dict(sum((Counter(t['background_status_messages']) for t in rows), Counter())),
            tasks_with_background_result=sum(t['background_result_messages'] > 0 for t in rows),
            feedback_in_non_verification_calls=sum(t['feedback_in_non_verification_calls'] for t in rows),
            official_p2p_failure_tasks=sum(bool(t.get('p2p_failures')) for t in rows),
            official_p2p_measured_tasks=sum(t.get('p2p_failures') is not None for t in rows),
            reference_exposed_tasks=sum((t.get('reference_annotation') or {}).get('first_reference_line') is not None for t in rows),
            reference_measured_tasks=sum(t.get('reference_annotation') is not None and
                                         t['reference_annotation'].get('measurement_status') in (None, 'measured') for t in rows))
        if any((t.get('reference_annotation') or {}).get('measurement_status') for t in rows):
            measured = [t['reference_annotation'] for t in rows
                        if (t.get('reference_annotation') or {}).get('measurement_status') == 'measured']
            reached = [r for r in measured if r['located']]
            def reached_median(key):
                values = [r[key] for r in reached if r.get(key) is not None]
                return statistics.median(values) if values else None
            groups[label]['localization'] = dict(
                measured_tasks=len(measured), unmeasured_tasks=len(rows)-len(measured),
                located_tasks=len(reached), before_edit_tasks=sum(r['reference_before_edit'] for r in measured),
                mean_any_line_block_exposure=mean(r['reference_blocks_seen']/r['reference_blocks_total'] for r in measured),
                mean_reference_file_fraction=mean(r['reference_files_seen']/r['reference_files_total'] for r in measured),
                mean_hit_precision=mean(r.get('reference_fraction_at_hit') for r in reached),
                mean_cumulative_precision=mean(r.get('reference_fraction_through_hit') for r in reached),
                mean_line_metrics={key: mean((r.get('line_metrics') or {}).get(key) for r in measured)
                                   for key in ['gold_lines_shown', 'shown_lines', 'line_recall', 'line_precision', 'files_hit']},
                reached_only_medians={k: reached_median(k) for k in [
                    'first_reference_line', 'lines_to_locate', 'prompt_tokens_to_locate',
                    'completion_tokens_to_locate', 'measured_intervals_to_locate_seconds']})
    return groups


def paired_comparisons(trials):
    output = {}
    groups = {label: {t['instance_id']: t for t in trials if t['run'] == label} for label in dict.fromkeys(t['run'] for t in trials)}
    for label, target in groups.items():
        prefix, _, arm = label.rpartition('/')
        baseline = prefix + '/B' if prefix else 'B'
        if label == baseline or baseline not in groups:
            continue
        base = groups[baseline]
        ids = sorted(base.keys() & target.keys())
        graded = [iid for iid in ids if base[iid].get('resolved') is not None and target[iid].get('resolved') is not None]
        wins = [iid for iid in graded if target[iid]['resolved'] and not base[iid]['resolved']]
        losses = [iid for iid in graded if base[iid]['resolved'] and not target[iid]['resolved']]
        n = len(wins) + len(losses)
        p = min(1, 2 * sum(math.comb(n, k) for k in range(min(len(wins), len(losses)) + 1)) / 2**n) if n else 1
        output[label] = dict(baseline=baseline, paired_tasks=len(ids), graded_pairs=len(graded),
            only_baseline=sorted(base.keys() - target.keys()), only_treatment=sorted(target.keys() - base.keys()),
            wins=wins, losses=losses, resolved_difference_pp=100*(len(wins)-len(losses))/len(graded) if graded else None,
            exact_mcnemar_p=p,
            mean_paired_differences={key: mean(target[i][key]-base[i][key] for i in ids
                                            if target[i][key] is not None and base[i][key] is not None)
                                     for key in ['calls', 'observation_tokens', 'prompt_tokens', 'completion_tokens', 'elapsed_seconds']})
    return output








