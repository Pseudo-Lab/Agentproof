"""Augment GNU grep matches with budgeted Python AST context.

GNU grep owns matching, status and diagnostics. Recursive project searches use
Git's file membership. Context is added only to model-bound observations.
"""
import ast
import fnmatch
import keyword
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

REAL_GREP = next(p for p in ("/usr/bin/grep", "/bin/grep") if os.access(p, os.X_OK))
WHOLE_OUTPUT_CHARS = int(os.environ.get("ACI_OUTPUT_CHARS", "6000"))
MODEL_CHARS = min(6000, WHOLE_OUTPUT_CHARS)
LINE_CHARS = 200

# GNU grep 3.7 options. Short options taking an argument, options that turn the output
# into something other than matching lines (those run the unchanged grep), and the rest.
SHORT_ARG = set("ABCDXdefm")
SHORT_RAW = set("lLcqoZzbTuVh")
SHORT_OK = set("EFGPiyrRvnHswxaIU")
LONG = {  # name -> 0 no argument, 1 required, 2 optional (only with '=')
    "after-context": 1, "before-context": 1, "context": 2, "binary-files": 1, "color": 2, "colour": 2,
    "devices": 1, "directories": 1, "exclude": 1, "exclude-from": 1, "exclude-dir": 1, "file": 1,
    "group-separator": 1, "include": 1, "label": 1, "max-count": 1, "regexp": 1,
    "basic-regexp": 0, "extended-regexp": 0, "fixed-strings": 0, "perl-regexp": 0, "ignore-case": 0,
    "no-ignore-case": 0, "word-regexp": 0, "line-regexp": 0, "null-data": 0, "no-messages": 0,
    "invert-match": 0, "version": 0, "help": 0, "byte-offset": 0, "line-number": 0, "line-buffered": 0,
    "with-filename": 0, "no-filename": 0, "only-matching": 0, "quiet": 0, "silent": 0, "binary": 0,
    "text": 0, "recursive": 0, "dereference-recursive": 0, "files-without-match": 0,
    "files-with-matches": 0, "count": 0, "initial-tab": 0, "null": 0, "no-group-separator": 0,
    "unix-byte-offsets": 0,
}
LONG_RAW = {"files-without-match", "files-with-matches", "count", "quiet", "silent", "only-matching",
            "null", "null-data", "byte-offset", "initial-tab", "version", "help", "no-filename",
            "label", "unix-byte-offsets"}


class Raw(Exception):
    """Run the unchanged grep."""


# --------------------------------------------------------------------------- arguments

def parse_args(argv):
    """GNU getopt-style parse (with permutation) of the facts the wrapper needs."""
    opts = {"patterns": [], "pattern_file": False, "syntax": "G", "recursive": False, "invert": False,
            "context": 0, "raw_output": False, "exclude_dirs": [], "operands": [], "operand_indices": [], "argv": list(argv)}
    i, only_operands = 0, False
    while i < len(argv):
        arg = argv[i]
        i += 1
        if only_operands or arg == "-" or not arg.startswith("-"):
            opts["operands"].append(arg)
            opts["operand_indices"].append(i - 1)
            continue
        if arg == "--":
            only_operands = True
            continue
        if arg.startswith("--"):
            name, eq, value = arg[2:].partition("=")
            matches = [n for n in LONG if n == name] or [n for n in LONG if n.startswith(name)]
            if len(matches) != 1:
                raise Raw(f"option {arg}")
            name = matches[0]
            if LONG[name] == 1 and not eq:
                if i >= len(argv):
                    raise Raw("missing argument")
                value, i = argv[i], i + 1
            elif LONG[name] == 0 and eq:
                raise Raw(f"option {arg}")
            if name in LONG_RAW or (name in ("color", "colour") and value == "always"):
                opts['raw_output'] = True
            _apply(opts, name, value if eq or LONG[name] == 1 else None)
            continue
        cluster, j = arg[1:], 0
        while j < len(cluster):
            ch = cluster[j]
            j += 1
            if ch.isdigit():
                digits = ch
                while j < len(cluster) and cluster[j].isdigit():
                    digits, j = digits + cluster[j], j + 1
                opts["context"] = max(opts["context"], int(digits))
            elif ch in SHORT_ARG:
                value = cluster[j:]
                if not value:
                    if i >= len(argv):
                        raise Raw("missing argument")
                    value, i = argv[i], i + 1
                _apply(opts, ch, value)
                break
            elif ch in SHORT_RAW:
                opts['raw_output'] = True
            elif ch in SHORT_OK:
                _apply(opts, ch, None)
            else:
                raise Raw(f"option -{ch}")
    if not opts["patterns"] and not opts["pattern_file"]:
        if not opts["operands"]:
            raise Raw("no pattern")
        opts["patterns"].append(opts["operands"].pop(0))
        opts["operand_indices"].pop(0)
    if "-" in opts["operands"]:
        raise Raw("stdin operand")
    opts["filter"] = not opts["operands"] and not opts["recursive"]
    if opts["invert"] and not opts["filter"]:
        raise Raw("-v over files prints non-matching lines")
    return opts


def workspace():
    """Git declares project membership; resolve links before trusting a source."""
    root = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    if root.returncode:
        return None
    root = Path(root.stdout.strip()).resolve()
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others',
                             '--exclude-standard'], capture_output=True, check=True)
    files = set()
    for name in os.fsdecode(listed.stdout).split('\0'):
        if not name:
            continue
        path = root / name
        resolved = path.resolve()
        if (resolved.is_relative_to(root) and '.git' not in resolved.relative_to(root).parts
                and path.is_file()):
            files.add(path)
    return root, files


def scoped_args(opts):
    """Recursive repository search sees tracked and nonignored working files.

    Explicit external/ignored files retain ordinary grep behavior. No internal
    snapshot can become a candidate merely because it is under the worktree.
    """
    if not opts['recursive']:
        return opts['argv']
    scope = workspace()
    if scope is None:
        return opts['argv']
    root, members = scope
    operands = opts['operands'] or ['.']
    files, directories = [], False
    for operand in operands:
        path = Path(os.path.abspath(operand))
        if not path.is_dir():
            # Preserve missing-file diagnostics and explicitly requested files.
            files.append(operand)
            continue
        if not path.resolve().is_relative_to(root):
            files.append(operand)  # An explicit external search is still GNU grep.
            continue
        directories = True
        for candidate in sorted(members):
            if candidate.is_relative_to(path):
                directory_parts = (path.name, *candidate.relative_to(path).parts[:-1])
                if any(fnmatch.fnmatchcase(part, pattern) for part in directory_parts for pattern in opts['exclude_dirs']):
                    continue
                if candidate.is_symlink() and not opts.get('dereference'):
                    continue
                files.append(os.path.join(operand, str(candidate.relative_to(path))))
    if not directories:
        return opts['argv']
    if not files:
        return None
    argv = [v for i, v in enumerate(opts['argv']) if i not in opts['operand_indices']]
    # Recursive grep always prefixes file names, even with one surviving file.
    return ['-H', *argv, *files]


def project_records(records):
    scope = workspace()
    if scope is None:
        return [r for r in records if '.git' not in Path(r[0]).parts]
    return [r for r in records if Path(os.path.abspath(r[0])) in scope[1]]


def _apply(opts, name, value):
    if name in ("e", "regexp"):
        opts["patterns"].append(value)
    elif name in ("f", "file"):
        opts["pattern_file"] = True
    elif name in ("E", "extended-regexp"):
        opts["syntax"] = "E"
    elif name in ("F", "fixed-strings"):
        opts["syntax"] = "F"
    elif name in ("G", "basic-regexp"):
        opts["syntax"] = "G"
    elif name in ("P", "perl-regexp"):
        opts["syntax"] = "P"
    elif name in ("r", "R", "recursive", "dereference-recursive"):
        opts["recursive"] = True
        if name in ('R', 'dereference-recursive'):
            opts['dereference'] = True
    elif name == 'exclude-dir':
        opts['exclude_dirs'].append(value.rstrip('/'))
    elif name in ("d", "directories") and value == "recurse":
        opts["recursive"] = True
    elif name in ("v", "invert-match"):
        opts["invert"] = True
    elif name in ('n', 'line-number'):
        opts['numbered'] = True
    elif name in ('H', 'with-filename'):
        opts['filename'] = True
    elif name in ("A", "B", "C", "after-context", "before-context", "context"):
        if value is not None and not value.isdigit():
            raise Raw("context value")
        opts["context"] = max(opts["context"], int(value) if value else 2)


# Query parsing retained for recorded-trajectory audits; not used by the renderer.
# Pattern-level whitespace and anchors, removed before reading a symbol name.
_DECORATION = re.compile(r"\\s[*+]?|\[\[:space:\]\][*+]?|\[ \\t\][*+]?|\[\\t \][*+]?|\[ \][*+]?|\\t"
                         r"| [*+]|\\b|\\<|\\>")
_NAME = re.compile(r"^(?:(async)\s+)?(?:(def|class)\s+)?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*(?:\(.*|:.*)?$")
NOT_NAMES = set(keyword.kwlist) | {"self", "cls", "print", "True", "False", "None"}


def pattern_names(patterns, syntax):
    """[(prefix, name, qualifier)] if every pattern alternative is a decorated symbol name, else []."""
    names = []
    for pattern in patterns:
        if syntax == "F":
            alternatives = pattern.split("\n")
        elif syntax == "G":
            alternatives = pattern.split("\\|")
        else:
            if re.search(r"\([^)]*\|", pattern):
                return []
            alternatives = pattern.split("|")
        for alt in alternatives:
            text = alt.strip()
            if syntax != "F":
                text = text.removeprefix("^").removesuffix("$").removeprefix(".*").removesuffix(".*")
                text = _DECORATION.sub(" ", text)
                text = text.replace("\\(", "(").replace("\\.", ".").replace("\\:", ":")
            match = _NAME.match(text.strip())
            if not match:
                return []
            prefix = "def" if match.group(1) else match.group(2)
            qualifier, _, name = match.group(3).rpartition(".")
            if qualifier in ("self", "cls") or (qualifier and not qualifier[:1].isupper()):
                qualifier = ""
            if name in NOT_NAMES or len(name) < 3:
                return []
            names.append((prefix, name, qualifier))
    return names


def _ppid(pid):
    with open(f"/proc/{pid}/stat") as handle:
        return int(handle.read().rsplit(")", 1)[1].split()[1])


def _same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def shown_to_model():
    """True when stdout reaches the model directly or through the compile guard.

    mini runs the command with `docker exec`, so the top process of our process
    chain (parent pid 0) writes to the pipe mini reads. We show the compressed view
    only when our fd 1 is that same pipe. Anything else — a redirection, `$(…)`, or a
    pipe into another program gives a different fd and retains native bytes.
    observe.py may augment identifiable rows after the entire pipeline ends.
    """
    mine = os.fstat(1)
    # The compile guard buffers model-bound output before returning rejection
    # feedback. Accept only its ancestor shell's identical capture descriptor.
    capture_pid = os.environ.get("ACI_EDIT_REPORT_PID", "")
    guarded_file = (stat.S_ISREG(mine.st_mode)
                    and os.environ.get("ACI_SYNTAX_GUARD") == "1"
                    and capture_pid.isdecimal())
    if not stat.S_ISFIFO(mine.st_mode) and not guarded_file:
        return False
    chain, pid = [os.getpid()], os.getpid()
    while (parent := _ppid(pid)) != 0:
        chain.append(parent)
        pid = parent
    root = int(capture_pid) if guarded_file else int(os.environ.get("ACI_GREP_ROOT_PID") or chain[-1])
    if root not in chain:
        return False
    try:
        return _same(mine, os.stat(f"/proc/{root}/fd/1"))
    except OSError:
        return False


def clip(text):
    return text if len(text) <= LINE_CHARS else text[:LINE_CHARS] + "…"


def parse_null_output(data):
    records, other = [], []
    for raw in data.split(b'\n'):
        if not raw:
            continue
        path, separator, rest = raw.partition(b'\0')
        match = re.fullmatch(rb'(\d+):(.*)', rest, re.S)
        if not separator or not match:
            other.append(raw.decode(errors='replace'))
        else:
            records.append((os.fsdecode(path), int(match[1]), True,
                            match[2].decode(errors='replace')))
    return records, other


def source_scopes(path):
    """Read current source and its statements; no repository index or stale cache."""
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.read().splitlines()
        tree = ast.parse('\n'.join(lines)) if path.endswith('.py') else None
    except (OSError, UnicodeError, SyntaxError, ValueError):
        return [], []
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)] if tree else []
    for node in nodes:
        node.start = min([node.lineno] + [d.lineno for d in getattr(node, 'decorator_list', [])])
    return lines, sorted(nodes, key=lambda n: (n.end_lineno - n.start, n.start))


def scope_parts(node):
    """A definition header and intact body statements; class members show signatures."""
    body = getattr(node, 'body', [])
    if not isinstance(body, list) or not body:
        return [(node.start, node.end_lineno)]
    boundary = body[0].start
    parts, cursor = [(node.start, boundary - 1)], boundary
    for child in body:
        end = child.end_lineno
        if isinstance(node, ast.ClassDef) and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = child.body[0].lineno - 1
        parts.append((cursor, end))
        cursor = child.end_lineno + 1
    return parts if isinstance(node, ast.ClassDef) else parts[:1] + sorted(parts[1:], key=lambda span: span[1] - span[0])


def render(records, budget, wanted=()):
    """Preserve matches; prioritize named definitions and share context across peers."""
    footer = '[raw] Use /usr/bin/grep with the same arguments for the original output.'
    limit = budget - len(footer) - 2
    selected, matches, sources, groups, visible = {}, {}, {}, {}, set()

    def output():
        out = []
        for path, rows in selected.items():
            out.append(f'<file>{path}</file>')
            for key in sorted(visible):
                if key[0] != path:
                    continue
                node = groups[key][0]
                gaps, cursor = [], node.start
                for number in sorted(n for n in rows if node.start <= n <= node.end_lineno) + [node.end_lineno + 1]:
                    if cursor < number:
                        gaps.append(f'{cursor}-{number - 1}')
                    cursor = number + 1
                label = 'partial; omitted lines ' + ', '.join(gaps) if gaps else 'complete'
                out.append(f'  [scope lines {node.start}-{node.end_lineno}, {label}]')
            for number, text in sorted(rows.items()):
                out.append(f'{number}{":" if number in matches[path] else "-"}{text}')
        return '\n'.join(out) + ('\n' if out else '')

    omitted = False
    for path, number, _, text in records:
        matches.setdefault(path, set()).add(number)
        selected.setdefault(path, {})[number] = clip(text)
        if len(output()) > limit:
            del selected[path][number]
            if not selected[path]:
                del selected[path]
            omitted = True
            break
        omitted |= clip(text) != text

    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for path, rows in selected.items():
        source, nodes = source_scopes(path)
        if any(n > len(source) or clip(source[n - 1]) != text for n, text in rows.items()):
            continue
        sources[path] = source
        for number in rows:
            enclosing = [n for n in nodes if n.start <= number <= n.end_lineno]
            owner = next((n for n in enclosing if isinstance(n, definitions)), None)
            exact = owner is not None and any(
                owner.name == name and (not prefix or (prefix == 'class') == isinstance(owner, ast.ClassDef))
                for prefix, name, _ in wanted)
            node = owner if exact else next((n for n in enclosing
                if not isinstance(n, definitions) and isinstance(getattr(n, 'body', None), list)),
                next(iter(enclosing), None))
            if node is not None:
                groups[path, node.start, node.end_lineno] = (node, 0 if exact else 1, owner)


    def add(key, span, cap):
        path, _, _ = key
        rows, before, was_visible = selected[path], dict(selected[path]), key in visible
        owner = groups[key][2]
        if owner is not None:
            rows.update((n, sources[path][n - 1]) for n in range(owner.start, owner.body[0].start))
        first, last = span
        rows.update((n, sources[path][n - 1]) for n in range(first, last + 1))
        visible.add(key)
        if len(output()) <= cap:
            return True
        rows.clear()
        rows.update(before)
        if not was_visible:
            visible.remove(key)
        return False

    for priority in (0, 1):
        peers = [key for key, (_, rank, _) in groups.items() if rank == priority]
        pending = {}
        for index, key in enumerate(peers):
            node = groups[key][0]
            used = len(output())
            cap = used + (limit - used) // (len(peers) - index)
            expand = priority == 0 or not isinstance(node, definitions)
            if expand and add(key, (node.start, node.end_lineno), cap):
                continue
            parts = scope_parts(node)
            pending[key] = [span for span in (parts if expand else parts[:1]) if not add(key, span, cap)]
        # Reuse spare budget after every peer has had its share.
        for key, spans in pending.items():
            for span in spans:
                add(key, span, limit)
    text = output()
    if omitted:
        text += footer + '\n'
    return text if len(text) <= budget else ''


def transform(opts, budget):
    """Return raw bytes/status/rendered lines; no extra repository search."""
    result = subprocess.run(['grep', '--color=never', '-H', '-n', '--null', *opts['argv']],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, executable=REAL_GREP)
    records, other = parse_null_output(result.stdout)
    # Errors and non-line formats use the original command, including its diagnostics.
    if result.returncode > 1 or other:
        raise Raw('non-line output or grep error')
    sys.stderr.buffer.write(result.stderr)
    if not records:
        return b'', result.returncode, None
    if project_records(records) != records:
        raise Raw('explicit source outside the project')
    wanted = [] if opts['pattern_file'] or opts['invert'] else pattern_names(opts['patterns'], opts['syntax'])
    text = render(records, budget, wanted)
    return None, result.returncode, text.rstrip('\n').split('\n') if text else []


def main(argv):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        opts = parse_args(argv)
        argv = scoped_args(opts)
        if argv is None:
            return 1
        opts['argv'] = argv
        if opts['raw_output'] or opts['filter'] or opts['context'] or os.environ.get('ACI_GREP_OBSERVING') or not shown_to_model():
            raise Raw('plain grep output requested or consumed by another command')
        raw, code, lines = transform(opts, MODEL_CHARS)
    except Exception:
        os.execv(REAL_GREP, ['grep', *argv])
    sys.stdout.buffer.write(raw if lines is None else ('\n'.join(lines) + '\n').encode())
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
