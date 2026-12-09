#!/usr/bin/env python3
"""Audit recorded S round trips without executing any recorded command.

Immediate search/read transitions are opportunities to inspect, not avoidable
calls. The narrow parser deliberately leaves compound/unsupported reads unknown.
"""
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import posixpath
import re
import shlex


def path_name(path):
    return posixpath.normpath(path.removeprefix('/testbed/'))


def read_range(command):
    """Return (file, start, end) for one bounded sed read, including cat | sed."""
    if '\n' in command.strip():
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars='|;&<>')
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    if tokens[:2] == ['sed', '-n'] and len(tokens) == 4:
        expression, path = tokens[2:]
    elif tokens[:1] == ['cat'] and tokens.count('|') == 1:
        split = tokens.index('|')
        left, right = tokens[:split], tokens[split+1:]
        if left[1:2] in [['-n'], ['--number']]:
            left = [left[0], *left[2:]]
        if len(left) != 2 or len(right) != 3 or right[:2] != ['sed', '-n']:
            return None
        path, expression = left[1], right[2]
    else:
        return None
    match = re.fullmatch(r'(\d+)(?:,(\d+))?p', expression)
    if not match or path.startswith('-') or any(x in path for x in '$`*?[]'):
        return None
    start, end = int(match[1]), int(match[2] or match[1])
    return (path_name(path), start, end) if 0 < start <= end else None


def shown_definitions(observation):
    """Extract only G's explicit definition headers and numbered source rows."""
    definitions, rows, current = [], defaultdict(dict), None
    for line in (observation or '').splitlines():
        if match := re.match(r'^<file>(.+?)</file>', line):
            current = path_name(match[1])
        elif current and (match := re.fullmatch(r'\s*\[(def|method|class) (.+?), lines (\d+)-(\d+), definition\]', line)):
            definitions.append(dict(path=current, kind=match[1], name=match[2], start=int(match[3]), end=int(match[4])))
        elif current and (match := re.match(r'^(\d+)[:-](.*)$', line)):
            if not match[2].endswith('…'):
                rows[current][int(match[1])] = match[2]
    return definitions, rows


def simple_bare_grep(command, grep_module):
    if '\n' in command.strip():
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars='|;&<>')
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
        if not tokens or tokens[0] != 'grep' or any(t in {'|', '||', '&', '&&', ';', '>', '<', '>>'} for t in tokens):
            return False
        options = grep_module.parse_args(tokens[1:])
        names = grep_module.pattern_names(options['patterns'], options['syntax'])
        return bool(names) and not any(p for p, _, _ in names) and not options['context']
    except (ValueError, grep_module.Raw):
        return False


def audit(actions, grep_module):
    by_task = defaultdict(list)
    for action in actions:
        by_task[action['instance_id']].append(action)
    counts, pairs = Counter(), []
    for task, aa in by_task.items():
        aa.sort(key=lambda a: a['index'])
        for i, action in enumerate(aa):
            if action['role'] != 'Exploration':
                continue
            counts['S_calls'] += 1
            counts[action['subtype']] += 1
            counts['unchanged_repeats'] += int(action['unchanged_repeat'])
            if action['subtype'] != 'read' or not i:
                continue
            previous = aa[i-1]
            counts['read_after_'+previous['role']] += 1
            if previous['role'] != 'Exploration':
                continue
            counts['read_after_S_'+str(previous['subtype'])] += 1
            if previous['subtype'] != 'search':
                continue
            definitions, shown = shown_definitions(previous['observation'])
            span = read_range(action['command'])
            bare = simple_bare_grep(previous['command'], grep_module)
            overlap = [d for d in definitions if span and d['path'] == span[0] and d['start'] <= span[2] and d['end'] >= span[1]]
            fully_shown = bool(span) and all(n in shown[span[0]] for n in range(span[1], span[2]+1))
            row = dict(instance_id=task, search_index=previous['index'], read_index=action['index'],
                       search_command=previous['command'], read_command=action['command'],
                       bounded_read=span, simple_bare_grep=bare, shown_definitions=definitions,
                       overlapping_definitions=overlap, requested_range_numbers_already_shown=fully_shown,
                       previous_observation_chars=len(previous['observation'] or ''),
                       read_observation_chars=len(action['observation'] or ''))
            # Require one displayed definition, same-file range overlap, and a
            # no-context bare identifier query. This does not establish global
            # uniqueness or that adding its body fits the observation budget.
            row['bare_body_candidate'] = bool(bare and len(definitions) == 1 and overlap and not fully_shown)
            counts['search_read_bounded'] += int(span is not None)
            counts['search_read_overlaps_shown_definition'] += int(bool(overlap))
            counts['search_read_range_numbers_already_shown'] += int(fully_shown)
            counts['bare_body_candidates'] += int(row['bare_body_candidate'])
            pairs.append(row)
    return dict(tasks=len(by_task), counts=dict(counts), search_read_pairs=pairs)




