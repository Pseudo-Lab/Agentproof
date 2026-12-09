"""Augment final shell observations, leaving intermediate pipe bytes intact.

Only line-preserving pipelines with identifiable source operands are eligible.
Unknown shell syntax/programs execute normally. No command is replayed, and
every displayed source row must match the actual final output and current file.
"""
import ast
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grep_dispatch as grep


def _read_plan(stage):
    cmd = os.path.basename(stage[0])
    args = stage[1:]
    if cmd == 'cat':
        files = [a for a in args if not a.startswith('-')]
        if len(files) == 1 and files[0].endswith('.py') and all(a in ('-n', '-b', files[0]) for a in args):
            return dict(kind='read', path=files[0], start_line=1, end_line=None)
    elif cmd == 'nl':
        files = [a for a in args if not a.startswith('-')]
        if len(files) == 1 and files[0].endswith('.py'):
            return dict(kind='read', path=files[0], start_line=1, end_line=None)
    elif cmd == 'sed' and len(args) == 3 and args[0] == '-n' and args[2].endswith('.py'):
        m = re.fullmatch(r'([0-9]+),([0-9]+)p', args[1])
        if m:
            return dict(kind='read', path=args[2], start_line=int(m.group(1)), end_line=int(m.group(2)))
    return None


def plan(command):
    # shlex is a tokenizer, not a shell interpreter. Reject expansion, compound
    # commands and redirection instead of guessing their resulting provenance.
    if any(c in command for c in '$`\n'):
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars='|&;<>()')
    lexer.whitespace_split = True
    tokens = list(lexer)
    stages = [[]]
    for token in tokens:
        if token == '|':
            stages.append([])
        elif token in ('&', '&&', ';', '||', '<', '>', '>>', '(', ')', '<<', '|&'):
            return None
        else:
            stages[-1].append(token)
    if len(stages) == 1:
        return _read_plan(stages[0])
    if len(stages) < 2 or any(not stage for stage in stages):
        return None
    source = None
    if stages[0][0] in ('cat', '/bin/cat', '/usr/bin/cat'):
        if len(stages[0]) != 2 or stages[0][1].startswith('-'):
            return None
        source = stages.pop(0)[1]
    first = stages.pop(0)
    if first[0] != 'grep':
        return None
    try:
        opts = grep.parse_args(first[1:])
        if opts['raw_output'] or opts['context'] or opts['filter'] != (source is not None):
            return None
        operands = [source] if source else opts['operands']
        # The native shell owns glob expansion. Its expanded operands are not
        # available here, so an unresolved glob grants no source attribution.
        if any(any(c in p for c in '*?[') for p in operands):
            return None
        for stage in stages:
            if stage[0] == 'grep':
                downstream = grep.parse_args(stage[1:])
                if (downstream['raw_output'] or not downstream['filter'] or downstream['context']
                        or downstream.get('numbered') or downstream.get('filename')):
                    return None
            elif stage[0] in ('head', 'tail'):
                if not re.fullmatch(r'(?:|-[0-9]+|(?:-n|--lines)(?:=| )?[+-]?[0-9]+)', ' '.join(stage[1:])):
                    return None
            else:
                return None
        return dict(opts=opts, source=source,
                    filename=bool(opts.get('filename') or (not source and (opts['recursive'] or len(operands) > 1))),
                    single=source or (operands[0] if len(operands) == 1 else None))
    except (ValueError, grep.Raw):
        return None


def augment_read(output, path, budget, start_line=1, end_line=None):
    """When generous read output exceeds budget, append an AST outline of remaining definitions."""
    if budget < 4000 or len(output) <= budget:
        return output
    lines, nodes = grep.source_scopes(path)
    if not nodes:
        return output
    head_budget = max(400, budget - 650)
    prefix = output[:head_budget]
    cutoff_line = start_line + prefix.count('\n')
    limit_line = end_line if end_line is not None else len(lines)
    defs = []
    for n in sorted(nodes, key=lambda x: x.lineno):
        if cutoff_line < n.lineno <= limit_line and isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = 'class' if isinstance(n, ast.ClassDef) else 'def'
            defs.append(f"L{n.lineno} {kind} {n.name}")
    if not defs:
        return output
    header = f"\n[outline] truncated at L{cutoff_line}/{limit_line}; remaining definitions:\n"
    body = []
    used = len(prefix) + len(header)
    for item in defs:
        if used + len(item) + 2 > budget:
            body.append("...")
            break
        body.append(item)
        used += len(item) + 2
    return prefix + header + ", ".join(body) + "\n"


def augment_cat(output, path, budget):
    return augment_read(output, path, budget)


def augment(output, context):
    if context.get('kind') == 'read':
        return augment_read(output, context['path'], grep.MODEL_CHARS,
                            context.get('start_line', 1), context.get('end_line'))
    records, untouched, cache = [], [], {}
    scope = grep.workspace()
    for row in output.splitlines():
        path, text = context['single'], row
        if context['filename']:
            path, separator, text = row.partition(':')
            if not separator:
                untouched.append(row)
                continue
        if (not path or not path.endswith('.py') or '.git' in Path(path).parts
                or (scope is not None and Path(os.path.abspath(path)) not in scope[1])):
            untouched.append(row)
            continue
        if path not in cache:
            cache[path] = grep.source_scopes(path)[0]
        lines = cache[path]
        if context['opts'].get('numbered'):
            number, separator, text = text.partition(':')
            matches = [int(number)] if separator and number.isdecimal() else []
        else:
            matches = [n for n, value in enumerate(lines, 1) if value == text]
        # Repeated identical lines without source numbers are ambiguous.
        if len(matches) == 1 and 1 <= matches[0] <= len(lines) and lines[matches[0] - 1] == text:
            records.append((path, matches[0], True, text))
        else:
            untouched.append(row)
    if not records:
        return output
    opts = context['opts']
    wanted = [] if opts['pattern_file'] or opts['invert'] else grep.pattern_names(opts['patterns'], opts['syntax'])
    prefix = '\n'.join(untouched) + '\n' if untouched else ''
    budget = grep.MODEL_CHARS - len(prefix)
    if budget <= 0:
        return output
    rendered = grep.render(records, budget, wanted)
    if not rendered:
        return output
    return prefix + rendered


def main(argv):
    # Configured as an interpreter prefix: observe.py bash -c COMMAND.
    context = None
    if not os.environ.get('ACI_GREP_RAW') and len(argv) == 3 and argv[:2] == ['bash', '-c']:
        try:
            context = plan(argv[2])
        except ValueError:
            pass
    if context is None:
        os.execvp(argv[0], argv)
    result = subprocess.run(argv, stdout=subprocess.PIPE, env=dict(os.environ, ACI_GREP_OBSERVING='1'))
    try:
        output = augment(result.stdout.decode('utf-8'), context).encode('utf-8')
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        output = result.stdout
    sys.stdout.buffer.write(output)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
