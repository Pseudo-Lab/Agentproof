#!/usr/bin/env python3
"""Describe explicit reads after editing attempts; never execute trace commands."""
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import statistics

from _evaluation.search_roundtrips import read_range


def is_edit(action):
    return action['role'] == 'Editing' and action['subtype'] == 'change_attempt'


def is_read(action):
    return action['role'] == 'Exploration' and action['subtype'] == 'read'


def interrupts_version(action):
    # The historical logs do not record every intermediate source snapshot.
    # End the observation window at any classified editing mutation, including
    # mixed actions. This does not claim all such attempts changed a file.
    # A pure preparation action may write a helper without applying it to
    # production source. It is neither an edit denominator nor a new version.
    preparation = action['role'] == 'Editing' and action['subtype'] == 'preparation'
    return action['mutation_attempt'] and 'Editing' in action['roles'] and not preparation


def mentions_target(command, paths):
    # A textual target match is weaker than validating a successful same-file
    # read. Require path boundaries so a.py does not match a.py.backup.
    return any(re.search(r'(?<![\w./-])(?:/testbed/|\./)?'+re.escape(path)+r'(?![\w./-])', command)
               for path in paths)


def audit(actions):
    tasks = defaultdict(list)
    for action in actions:
        tasks[action['instance_id']].append(action)
    counts = Counter({key:0 for key in ['editing_attempts','immediate_read','delayed_read',
                                       'no_read_before_next_edit_or_end']})
    next_roles, details = Counter(), []
    for task, aa in tasks.items():
        aa.sort(key=lambda a:a['index'])
        for i, action in enumerate(aa):
            following = aa[i+1] if i+1 < len(aa) else None
            if action['role'] == 'Editing':
                counts['all_E_actions'] += 1
                counts['all_E_immediate_reads'] += int(following is not None and is_read(following))
            if not is_edit(action):
                continue
            tail = aa[i+1:]
            boundary = next((j for j,a in enumerate(tail) if interrupts_version(a)), len(tail))
            window = tail[:boundary]
            reads = [a for a in window if is_read(a)]
            immediate = following is not None and is_read(following)
            outcome = 'immediate_read' if immediate else 'delayed_read' if reads else 'no_read_before_next_edit_or_end'
            next_role = following['role']+'/'+str(following['subtype']) if following else 'End'
            paths = sorted({p.removeprefix('/testbed/').removeprefix('./') for p in action['static_writes']})
            same_target = any(mentions_target(r['command'], paths) for r in reads)
            immediate_target = 'not_immediate_read'
            if immediate:
                immediate_target = ('write_target_unknown' if not paths else 'mentions_write_target'
                                    if mentions_target(following['command'], paths) else 'other_or_dynamic_target')
            counts['editing_attempts'] += 1
            counts[outcome] += 1
            if immediate:
                counts['immediate_'+immediate_target] += 1
            counts['read_mentions_write_target_before_next_edit_or_end'] += int(same_target)
            counts['returncode_nonzero'] += int(action['returncode'] not in (0, None))
            counts['returncode_missing'] += int(action['returncode'] is None)
            if action['returncode'] == 0:
                counts['returncode_zero_attempts'] += 1
                counts['returncode_zero_'+outcome] += 1
            next_roles[next_role] += 1
            details.append(dict(instance_id=task, edit_index=action['index'], edit_command=action['command'],
                                static_write_paths=paths, returncode=action['returncode'], outcome=outcome,
                                next_role=next_role, next_command=following['command'] if following else None,
                                immediate_target=immediate_target,
                                immediate_bounded_read=read_range(following['command']) if immediate else None,
                                immediate_read_chars=following['observation_chars'] if immediate else None,
                                read_indices_before_next_edit_or_end=[r['index'] for r in reads],
                                target_mentioned_before_next_edit_or_end=same_target,
                                window_end='next_edit_attempt' if boundary<len(tail) else 'trajectory_end'))
    sizes=[d['immediate_read_chars'] for d in details if d['immediate_read_chars'] is not None]
    counts['no_immediate_read'] = counts['editing_attempts']-counts['immediate_read']
    counts['immediate_read_bounded_range'] = sum(d['immediate_bounded_read'] is not None for d in details)
    assert sum(counts[k] for k in ['immediate_read','delayed_read','no_read_before_next_edit_or_end']) == counts['editing_attempts']
    return dict(tasks=len(tasks), counts=dict(counts), next_roles=dict(next_roles),
                immediate_read_chars_median=statistics.median(sizes) if sizes else None,
                immediate_read_chars_mean=statistics.mean(sizes) if sizes else None, details=details)




