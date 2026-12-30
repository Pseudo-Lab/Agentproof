"""Evidence-only V1--V4 for qat_sev_report; no runner or independent CLI.

An event binds immutable before/current code, native test reports, an independent
public panel and the exact final observation. Missing evidence is not a pass.
Test IDs are compared literally, including all parameter text.
"""
from collections import Counter, defaultdict
import difflib
import hashlib
import json
from pathlib import Path
import re

SCHEMA = 'qat_verification_evidence_v1'
KEYS = ('V1', 'V2', 'V3', 'V4')
KNOWN = {'passed', 'failed', 'error'}
FAILED = {'failed', 'error'}
WARNING = re.compile(r'^\s*(failed|error) \((.*?)\) \[base=([^,]+), current=([^\]]+)\]: (.*)$', re.M)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Evidence:
    def __init__(self, path, inputs):
        self.path = Path(path).resolve()
        self.inputs = inputs
        self.inputs[str(self.path)] = digest(self.path)
        document = json.loads(self.path.read_text())
        if document.get('schema') != SCHEMA:
            raise ValueError('unsupported verification evidence schema')
        self.events = defaultdict(list)
        seen = set()
        for event in document['events']:
            identity = (event['source_sha256'], event['event_id'])
            if identity in seen:
                raise ValueError('duplicate verification event')
            seen.add(identity)
            self.events[event['source_sha256']].append(event)
        self.used = set()

    def artifact(self, ref, text=False):
        path = (self.path.parent / ref['path']).resolve()
        if digest(path) != ref['sha256']:
            raise ValueError('verification artifact hash mismatch: ' + str(path))
        self.inputs[str(path)] = ref['sha256']
        return path.read_text() if text else json.loads(path.read_text())

    def run(self, ref, revision, environment):
        if ref is None:
            return None
        value = self.artifact(ref)
        if value.get('revision') != revision or value.get('environment') != environment:
            raise ValueError('verification run code/environment mismatch')
        result = value['result']
        # Prefer per-case native reports, never a function/class aggregate.
        native = result.get('test_units')
        if native is not None and 'units' in native:
            statuses = {}
            for unit in native['units'].values():
                for node, state in unit['cases'].items():
                    if node in statuses:
                        raise ValueError('test ID appears in multiple native units')
                    statuses[node] = state
            cases = native.get('case_reports', {})
            executed = {n for n, c in cases.items() if c.get('started', 0) > 0}
            if not cases:
                executed = {n for n, s in statuses.items() if s in KNOWN}
        else:
            statuses = dict(result.get('status', {}))
            cases = {}
            executed = {n for n, s in statuses.items() if s in KNOWN}
        return dict(status=statuses, cases=cases, executed=executed, result=result,
                    artifact_sha256=ref['sha256'])

    def attach(self, row):
        events = self.events.get(row['source_sha256'], [])
        for event in events:
            if event['instance_id'] != row['instance_id']:
                raise ValueError('verification trajectory/task mismatch')
        self.used.add(row['source_sha256'])
        return aggregate([measure_event(event, self) for event in events])

    def validate_used(self):
        if self.events.keys() - self.used:
            raise ValueError('verification evidence contains trajectories outside this report')


def fraction(numerator, denominator, reason=None):
    return dict(numerator=numerator, denominator=denominator,
                value=numerator / denominator if denominator else None,
                unavailable=reason if not denominator else None)


def statuses(run):
    return run['status'] if run else {}


def new_failures(before, current):
    return {n for n, s in statuses(current).items()
            if s in FAILED and statuses(before).get(n) == 'passed'}


def parse_feedback(text, ids):
    """Parse the existing explicit paired-result grammar; no prose inference.

    Longest exact ID first avoids prefix/parameter collisions. An unknown or
    truncated ID stays an unadjudicable warning, not a false positive.
    """
    result = []
    ordered = sorted(ids, key=lambda n: (-len(n), n))
    for match in WARNING.finditer(text):
        state, label, before, current, tail = match.groups()
        node = next((n for n in ordered if tail == n or tail.startswith(n + ': ')), None)
        result.append(dict(node=node, literal=tail, new=label == 'new', before=before,
                           current=current, state=state,
                           detail=tail[len(node) + 2:] if node and tail.startswith(node + ': ') else ''))
    return result


def line_coverage(event, evidence, current):
    trace = event.get('trace')
    pair = event.get('sources')
    if trace is None or pair is None or current is None:
        return fraction(0, 0, 'current trace/source pair absent'), {}
    observed = evidence.run(trace['run'], event['current_revision'], event['environment'])
    if (not current['executed'] or current['result'].get('outcome') not in ('passed', 'failed')
            or observed['result'].get('outcome') not in ('passed', 'failed')
            or statuses(observed) != statuses(current)
            or observed['result'].get('returncode') != current['result'].get('returncode')):
        return fraction(0, 0, 'traced/native current outcomes differ'), dict(native_parity=False)
    profile = evidence.artifact(trace['profile'])
    changed, executable, covered = set(), set(), set()
    contexts = profile.get('raw_contexts', profile.get('contexts', {}))
    deleted = 0
    for path in sorted(pair['before'].keys() | pair['current'].keys()):
        before_ref, now_ref = pair['before'].get(path), pair['current'].get(path)
        old = evidence.artifact(before_ref, text=True).splitlines() if before_ref else []
        now = evidence.artifact(now_ref, text=True).splitlines() if now_ref else []
        added = set()
        for tag, a, b, c, d in difflib.SequenceMatcher(None, old, now, autojunk=False).get_opcodes():
            if tag in ('replace', 'insert'):
                added.update(range(c + 1, d + 1))
            if tag in ('replace', 'delete'):
                deleted += b - a
        if not added:
            continue
        changed.update((path, n) for n in added)
        if not now_ref or any(profile.get(key, {}).get(path) != now_ref['sha256'] for key in ('source_hashes_before', 'source_hashes_after')):
            return fraction(0, 0, 'current trace/source hash mismatch'), dict(native_parity=True)
        lines = profile.get('executable_lines', {}).get(path)
        if lines is None:
            return fraction(0, 0, 'native executable-line inventory absent'), dict(native_parity=True)
        if not added <= set(profile.get('requested_lines', {}).get(path, [])):
            return fraction(0, 0, 'trace did not inventory every current changed line'), dict(native_parity=True)
        targets = added & set(lines)
        executable.update((path, n) for n in targets)
        for node in current['executed']:
            covered.update((path, n) for n in targets & set(contexts.get(node, {}).get(path, [])))
    return fraction(len(covered), len(executable), 'no executable current changed lines'), dict(
        native_parity=True, changed_lines=len(changed), deleted_lines=deleted,
        covered_lines=sorted(covered), executable_lines=sorted(executable),
        opaque_contexts=profile.get('opaque_contexts', []),
        scope='observed current-process test contexts; shared setup/fixture ownership is not per-test execution')


def measure_event(event, evidence):
    before_revision, current_revision = event['before_revision'], event['current_revision']
    environment = event['environment']
    selected = event.get('selected', {})
    before = evidence.run(selected.get('before'), before_revision, environment)
    current = evidence.run(selected.get('current'), current_revision, environment)
    reference = event.get('reference')
    rb = rc = None
    panel = set()
    scope = None
    if reference:
        declaration = evidence.artifact(reference['panel'])
        if declaration['scope'] not in ('public_panel', 'selector_union'):
            raise ValueError('unknown reference panel scope')
        scope = declaration['scope']
        if scope == 'public_panel' and declaration.get('fixed_before_selection') is not True:
            raise ValueError('reference public panel must be fixed independently before selection')
        panel = set(declaration['test_ids'])
        if len(panel) != len(declaration['test_ids']):
            raise ValueError('duplicate reference test IDs')
        rb = evidence.run(reference.get('before'), before_revision, environment)
        rc = evidence.run(reference.get('current'), current_revision, environment)
        if any(r and s and r['artifact_sha256'] == s['artifact_sha256'] for r, s in ((rb, before), (rc, current))):
            raise ValueError('selected report cannot certify its own independent reference')
    adjudicated = {n for n in panel if statuses(rb).get(n) in KNOWN and statuses(rc).get(n) in KNOWN}
    positive = new_failures(rb, rc) & adjudicated
    detected = positive & new_failures(before, current)
    planned = set(selected.get('planned_test_ids', []))
    missing = {n: ('not_selected' if 'planned_test_ids' in selected and n not in planned
                   else 'before_unobserved' if statuses(before).get(n) not in KNOWN
                   else 'current_unobserved' if statuses(current).get(n) not in KNOWN
                   else 'transition_disagrees') for n in positive - detected}
    feedback = event.get('feedback')
    text = evidence.artifact(feedback['observation'], text=True) if feedback else None
    same_version = bool(feedback and feedback.get('before_revision') == before_revision and feedback.get('current_revision') == current_revision)
    known_ids = panel | statuses(before).keys() | statuses(current).keys()
    facts = parse_feedback(text or '', known_ids)
    warnings = {f['node'] or f['literal'] for f in facts if f['new']}
    valid_warnings = warnings & adjudicated if same_version else set()
    v2 = fraction(len(valid_warnings & positive), len(valid_warnings),
                  'observation absent' if text is None else 'no independently adjudicable warnings')
    # Version is part of an identity/status fact, not inferred from temporal proximity.
    marker = f'[version] before={before_revision}; current={current_revision}'
    version_visible = same_version and marker in (text or '')
    failed = {n for n, s in statuses(current).items() if s in FAILED}
    retained, details, retained_details, missing_details = set(), set(), set(), 0
    for node in failed:
        rows = [f for f in facts if f['node'] == node and f['current'] == statuses(current)[node]
                and f['state'] == statuses(current)[node] and f['before'] == statuses(before).get(node, 'unobserved')]
        if rows and version_visible:
            retained.add(node)
        reports = (current or {}).get('cases', {}).get(node, {}).get('reports', [])
        found = False
        for report in reports:
            if report.get('outcome') != 'failed':
                continue
            values = []
            if report.get('message'):
                values.append(('message', ' '.join(report['message'].splitlines())))
            if report.get('location'):
                loc = report['location']
                values.append(('location', f"{loc['path']}:{loc['line']}"))
            for kind, value in values:
                found = True
                fact = (node, report['when'], kind, value)
                details.add(fact)
                if version_visible and any(value in row['detail'] for row in rows):
                    retained_details.add(fact)
        missing_details += not found
    v3, trace_audit = line_coverage(event, evidence, current)
    negative_panel = bool(panel) and adjudicated == panel and not positive
    v1_reason = ('independent reference absent' if not reference else
                 'reference has no adjudicable test IDs' if not adjudicated else 'no new failures in adjudicated panel')
    return dict(event_id=event['event_id'], reference_scope=scope,
        metrics={'V1': fraction(len(detected), len(positive), v1_reason),
                 'V2': v2, 'V3': v3,
                 'V4': fraction(len(retained), len(failed), 'no raw confirmed failures') if text is not None
                       else fraction(0, 0, 'final observation absent')},
        details=fraction(len(retained_details), len(details), 'no raw diagnostic facts') if text is not None else fraction(0, 0, 'final observation absent'),
        audit=dict(panel_ids=len(panel), panel_adjudicated=len(adjudicated),
            positive_ids=sorted(positive), detected_ids=sorted(detected), misses=missing,
            warnings=len(warnings) if text is not None else None, adjudicable_warnings=len(valid_warnings),
            false_warning_ids=sorted(valid_warnings - positive), unadjudicable_warnings=sorted(warnings - valid_warnings),
            patch_hit=bool(detected) if positive else None,
            negative_patch_false_alarm=bool(valid_warnings) if negative_panel and text is not None and same_version else None,
            selected_ids=len(planned) if 'planned_test_ids' in selected else None,
            native_units=selected.get('native_units'),
            executed_ids=len(current['executed']) if current else None,
            completed_ids=sum(s in KNOWN for s in statuses(current).values()) if current else None,
            reference_executed_ids=len(rc['executed']) if rc else None,
            current_state=current['result'].get('outcome') if current else 'unobserved',
            current_timed_out=current['result'].get('timed_out', False) if current else None,
            current_seconds=current['result'].get('seconds') if current else None,
            before_seconds=before['result'].get('seconds') if before else None,
            diagnostics_missing=missing_details, version_visible=version_visible, trace=trace_audit,
            costs=event.get('costs', {})))


def aggregate(events):
    # Public-panel and selector-union recall must not silently share a denominator.
    scopes = {e['reference_scope'] for e in events if e['reference_scope']}
    if len(scopes) > 1:
        raise ValueError('mixed reference scopes in one task; report separately')
    metrics = {}
    for key in KEYS:
        measured = [e['metrics'][key] for e in events if e['metrics'][key]['value'] is not None]
        metrics[key] = fraction(sum(m['numerator'] for m in measured), sum(m['denominator'] for m in measured),
                                'no measurable events')
        metrics[key]['measured_events'] = len(measured)
        metrics[key]['total_events'] = len(events)
        metrics[key]['missing_reasons'] = dict(Counter(e['metrics'][key]['unavailable'] for e in events if e['metrics'][key]['value'] is None))
    return dict(schema=SCHEMA, metrics=metrics, events=events, reference_scope=next(iter(scopes), None))


def attach(row, evidence=None):
    result = evidence.attach(row) if evidence else aggregate([])
    row['verification'] = result
    row['values'].update({k: result['metrics'][k]['value'] for k in KEYS})
