"""Read-only bash-call outcomes and pinned editor receipts (no standalone CLI).

Exit status is an execution result, not patch correctness or interface misuse.
Receipts are conservative evidence: compound/unparseable output stays unknown.
"""
import math
from pathlib import Path
import re

import bashlex

from .trajectory_diagnosis import heredocs

SCHEMA = 'command_outcomes_v2'
PROCESS_STATES = ('exit_zero', 'exit_nonzero', 'unknown', 'not_executed', 'terminal_submit')
EDITOR_STATES = ('success', 'failure', 'mixed', 'unknown')
# User-approved failure-only summary. Receipt states remain audit evidence, not
# competing performance categories. Absence of a failure receipt is not success.
LEGACY_METRIC_KEYS = [f'editor.{s}' for s in EDITOR_STATES]
METRIC_KEYS = ([f'command.{s}' for s in PROCESS_STATES] +
               ['editor.calls', 'editor.explicit_failure', 'editor.failure_exit_zero',
                'editor.success_exit_nonzero', 'command.parse_unknown'])
TOOL_FAMILIES = {'sweagent_lint': {'edit'}, 'codestruct': {'editCode', 'str_replace', 'create_file'}}
CONTRACT_FILES = [
    'tools/swe-agent/edit/upstream/windowed_edit_linting/bin/edit',
    'tools/codestruct/editing/upstream/ast_edit/bin/editCode',
    'tools/codestruct/editing/upstream/str_replace/bin/str_replace',
    'tools/codestruct/editing/upstream/str_replace/bin/create_file',
]


def process_state(action):
    status = action.get('observation_status')
    if status == 'not_executed':
        return 'not_executed'
    if status == 'terminal_submit_without_tool_observation':
        return 'terminal_submit'
    code = action.get('returncode')
    if status != 'observed' or not isinstance(code, (int, float)) or not math.isfinite(code):
        return 'unknown'
    return 'exit_zero' if code == 0 else 'exit_nonzero'


def mask_ansi_c_literals(command):
    """Hide literal payload from bashlex, which misparses backticks in $'…'.

    Only the literal contents are replaced; shell structure is retained. Regular
    quoted strings and escapes are respected. This is lexical analysis, never
    execution/expansion of recorded commands.
    """
    parts, i, quote = [], 0, None
    while i < len(command):
        char = command[i]
        if quote is None and char == '#' and (i == 0 or command[i-1] in ' \t\n;|&()'):
            end = command.find('\n', i)
            if end < 0:
                parts.append(command[i:]); break
            parts.append(command[i:end+1]); i = end+1
            continue
        if char == "\\" and quote != "'" and i + 1 < len(command):
            parts.append(command[i:i+2]); i += 2
            continue
        if quote is None and command.startswith("$'", i):
            end = i + 2
            while end < len(command):
                if command[end] == "\\":
                    end += 2
                elif command[end] == "'":
                    break
                else:
                    end += 1
            if end >= len(command):
                raise ValueError('unterminated ANSI-C literal')
            parts.append("'__ANSI_C_LITERAL__'")
            i = end + 1
            continue
        if char in {"'", '"'}:
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        parts.append(char); i += 1
    return ''.join(parts)


def commands(command):
    """Recognize direct shell invocations, never names inside code/quoted arguments.

    Reuse the existing quoted-heredoc workaround. Dynamic shell constructs and
    redirections/pipelines may prevent output attribution even if names parse.
    """
    if not isinstance(command, str):
        return [], False, 'missing_command'
    names, opaque = [], []

    class Visitor(bashlex.ast.nodevisitor):
        def visitcommand(self, node, parts):
            words = [p for p in parts if p.kind == 'word']
            if words:
                names.append(Path(words[0].word).name)
                if words[0].parts:
                    opaque.append('dynamic_command')
            elif any(p.kind == 'assignment' for p in parts):
                opaque.append('assignment')

        def visitnode(self, node):
            if node.kind in {'function', 'if', 'for', 'while', 'until', 'commandsubstitution',
                             'processsubstitution', 'pipeline', 'subshell'}:
                opaque.append(node.kind)
            if node.kind == 'operator' and node.op == '&':
                opaque.append('background')
            if node.kind == 'redirect':
                opaque.append('redirect')

    try:
        for node in bashlex.parse(mask_ansi_c_literals(heredocs(command)[0])):
            Visitor().visit(node)
    except (bashlex.errors.ParsingError, ValueError, NotImplementedError, IndexError, AttributeError, RecursionError) as error:
        return [], False, type(error).__name__
    except TypeError as error:
        # bashlex 0.18 constructs ParsingError incorrectly for an unclosed backtick.
        if not str(error).startswith("ParsingError.__init__() missing"):
            raise
        return [], False, 'ParsingError'
    return names, not opaque, ','.join(sorted(set(opaque))) or None


def receipt_output(output):
    """Remove CodeStruct's multiline source previews before matching receipts."""
    # str_replace prints exactly min(length, 50) source characters, then '...'.
    pattern = re.compile(r'(?m)^(?:Old|New) text \((\d+) chars\): ')
    spans = []
    for match in pattern.finditer(output):
        end = match.end() + min(int(match[1]), 50)
        if output[end:end+4] == '...\n':
            spans.append((match.start(), end+4))
    for start, end in reversed(spans):
        output = output[:start] + '[source preview omitted]\n' + output[end:]
    # The failed-match preview has no length field and may contain newlines.
    # Treat the remainder as ambiguous instead of reading it as more receipts.
    output = output.split('\nSearched for: ', 1)[0]
    return output


def editor_receipt(names, attributable, output, enabled):
    editors = sorted(set(names) & enabled)
    if not editors:
        return 'not_applicable', [], 'no_supported_editor_invocation'
    if output is None:
        return 'unknown', [], 'no_output'
    if not attributable:
        return 'unknown', [], 'shell_output_attribution_unavailable'
    # Window viewers print numbered source; quiet shell scaffolding is allowed.
    safe = enabled | {'cd', 'export', ':', 'true', 'false'}
    if enabled == TOOL_FAMILIES['sweagent_lint']:
        safe |= {'open', 'goto', 'scroll_down', 'scroll_up'}
    unsafe = set(names) - safe
    # An observed shell "command not found" cannot have emitted an editor receipt.
    # This also covers an applied edit followed by a malformed heredoc terminator.
    missing = set(re.findall(r'(?m)^bash: line \d+: ([^:\n]+): command not found$', output))
    if unsafe - missing:
        return 'unknown', [], 'compound_output_from_other_commands'
    output = receipt_output(output)
    evidence = []
    for number, line in enumerate(output.splitlines(), 1):
        result = None
        if 'edit' in editors:
            if line == 'File updated. Please review the changes and make sure they are correct':
                result = 'success'
            elif (line in {'No file opened. Use the `open` command first.',
                           'Usage: edit <start_line>:<end_line>',
                           'Your changes have NOT been applied. Please fix your edit command and try again.'}
                  or line.startswith('Your proposed edit has introduced new syntax error(s).')
                  or re.match(r'(?:[^\s]*/)?edit: error: ', line)):
                result = 'failure'
        if 'editCode' in editors:
            if re.match(r"✅ Successfully executed (?:replace_node|insert_node|delete_node|replace_in_node) on '", line) or line == '✅ String replacement completed successfully':
                result = 'success'
            elif line.startswith('❌ Error: ') or re.match(r'(?:[^\s]*/)?editCode: error: ', line):
                result = 'failure'
        if {'str_replace', 'create_file'} & set(editors):
            if (('str_replace' in editors and line.startswith('Success: Replaced text in ')) or
                    ('create_file' in editors and re.match(r'Success: (?:Created|Overwritten) ', line))):
                result = 'success'
            elif line.startswith('Error: ') or any(re.match(r'(?:[^\s]*/)?'+name+r': error: ', line) for name in editors):
                result = 'failure'
        if result:
            evidence.append(dict(result=result, text=line[:500]))
    outcomes = {e['result'] for e in evidence}
    state = 'mixed' if len(outcomes) == 2 else next(iter(outcomes)) if outcomes else 'unknown'
    return state, evidence, 'pinned_editor_receipts' if outcomes else 'no_supported_receipt'


def measure(data, actions):
    env = data.get('info', {}).get('config', {}).get('environment', {}).get('env', {})
    enabled = TOOL_FAMILIES.get(env.get('ACI_E_IMPLEMENTATION'), set()) if str(env.get('ACI_TOOL_E')) == '1' else set()
    counts = dict.fromkeys(METRIC_KEYS, 0)
    events = []
    for action in actions:
        state = process_state(action)
        counts['command.' + state] += 1
        names, attributable, parse_reason = commands(action.get('command'))
        parse_unknown = not names and parse_reason is not None
        counts['command.parse_unknown'] += int(parse_unknown)
        oi = action.get('observation_message_index')
        raw = data['messages'][oi].get('extra', {}).get('raw_output') if oi is not None else None
        # Only raw command output: transformed feedback may contain other tools' text.
        output = raw if isinstance(raw, str) and action.get('observation_status') == 'observed' else None
        outcome, evidence, reason = editor_receipt(names, attributable, output, enabled)
        if parse_unknown:
            outcome, reason = 'unclassified', 'command_parse_unavailable'
        if outcome in EDITOR_STATES:
            counts['editor.calls'] += 1
            counts['editor.explicit_failure'] += int(any(e['result'] == 'failure' for e in evidence))
            counts['editor.failure_exit_zero'] += int(outcome in {'failure', 'mixed'} and state == 'exit_zero')
            counts['editor.success_exit_nonzero'] += int(outcome in {'success', 'mixed'} and state == 'exit_nonzero')
        events.append(dict(action_index=action['index'], message_index=action['message_index'],
                           observation_message_index=oi, tool_call_id=action.get('tool_call_id'),
                           command=action.get('command'), returncode=action.get('returncode'),
                           process_outcome=state, editor_outcome=outcome, command_names=names,
                           explicit_editor_failure=any(e['result'] == 'failure' for e in evidence),
                           parser_reason=parse_reason, reason=reason, evidence=evidence,
                           output_source='raw_output' if output is not None else None))
    if sum(counts['command.' + s] for s in PROCESS_STATES) != len(actions):
        raise ValueError('command outcome accounting mismatch')
    if sum(e['explicit_editor_failure'] for e in events) != counts['editor.explicit_failure']:
        raise ValueError('explicit failure accounting mismatch')
    return dict(schema=SCHEMA, values=counts, events=events)
