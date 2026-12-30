"""Native-Python compile guard for one shell command; no task code is executed.

Back up only pre-existing dirty/untracked files. Clean files are recovered from
HEAD. A rejected command restores all captured changes, including non-Python
files, and the previous index. Keep this helper compatible with Python 3.5.
"""
import ast
import base64
import difflib
import json
import os
import re
import shlex
import shutil
import signal
import time
import stat
import subprocess
import sys
from pathlib import Path


def read_command(command, shadowed=()):
    """Compile a small literal read pipeline to pinned executables, or decline.

    This is an execution path, not a guess about arbitrary shell side effects.
    Unsupported shell syntax and options keep the normal transaction. Quoting
    every argument and using absolute paths avoids aliases, functions and PATH
    replacements. Installed S/U readers retain their original implementation.
    """
    if any(c in command.strip() for c in '$`\\\n\r;&<>(){}*?[]~#'):
        return None
    readers = {'cat', 'ls', 'head', 'tail', 'grep', 'sed'}
    pipeline = []
    for part in command.strip().split('|'):
        try:
            words = shlex.split(part)
        except ValueError:
            return None
        if not words or words[0] not in readers or words[0] in shadowed:
            return None
        name, args = words[0], words[1:]
        if name == 'sed' and not (len(args) >= 2 and args[0] == '-n'
                                 and re.match(r'^\d+(,\d+)?p$', args[1])
                                 and all(not p.startswith('-') for p in args[2:])):
            return None
        path = shutil.which(name)
        if not path:
            return None
        resolved = os.path.realpath(path)
        allowed = {os.path.realpath('/usr/bin/' + name), os.path.realpath('/bin/' + name)}
        for root in ('/root/aci-tools', '/opt/aci-tools'):
            bundle = {'grep': 'search-grep', 'cat': 'read-cat', 'ls': 'read-ls'}.get(name)
            if bundle:
                allowed.add(os.path.realpath(root + '/' + bundle + '/bin/' + name))
        if resolved not in allowed:
            return None
        # Pin the executable without changing the command name in diagnostics.
        # Keep exec inside a subshell so native shell exit handlers still run.
        pipeline.append('(builtin exec -a ' + shlex.quote(name) + ' ' +
                        ' '.join(shlex.quote(w) for w in [path] + args) + ')')
    return ' | '.join(pipeline) if pipeline else None


def git(*args):
    return subprocess.check_output(['git', '--no-optional-locks'] + list(args))


def paths(head):
    return set(os.fsdecode(p) for p in (
        git('diff', '--name-only', '-z', head, '--') +
        git('ls-files', '--others', '--exclude-standard', '-z')).split(b'\0') if p)


def read(path):
    p = Path(path)
    if p.is_symlink():
        return {'link': os.readlink(str(p))}
    if not p.is_file():
        return None
    return {'data': base64.b64encode(p.read_bytes()).decode('ascii'),
            'mode': stat.S_IMODE(p.stat().st_mode)}


def original(state, path):
    if path in state['files']:
        return state['files'][path]
    entry = subprocess.check_output(['git', 'ls-tree', '-z', state['head'], '--', path])
    if not entry:
        return None
    mode, kind, identity = entry.split(b'\t', 1)[0].split()
    if kind != b'blob':
        raise ValueError('unsupported Git entry: ' + path)
    raw = git('cat-file', 'blob', identity.decode('ascii'))
    if mode == b'120000':
        return {'link': os.fsdecode(raw)}
    return {'data': base64.b64encode(raw).decode('ascii'),
            'mode': 493 if mode == b'100755' else 420}


def syntax(record, path):
    if record is None or 'data' not in record:
        return None
    try:
        compile(base64.b64decode(record['data']), path, 'exec', dont_inherit=True)
    except (SyntaxError, ValueError, TypeError) as error:
        return {'type': type(error).__name__, 'line': getattr(error, 'lineno', None),
                'message': getattr(error, 'msg', str(error))}
    return None


def restore(path, record):
    p = Path(path)
    if p.is_symlink():
        p.unlink()
    if record is None:
        if p.exists():
            p.unlink()
    elif 'link' in record:
        if p.exists():
            p.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(record['link'], str(p))
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(base64.b64decode(record['data']))
        os.chmod(str(p), record['mode'])


def context(record, line):
    if record is None or 'data' not in record:
        return ['  (file did not exist)']
    # SyntaxError.text uses native decoding; replacement avoids feedback failure
    # for legacy source encodings. The original bytes are restored unchanged.
    lines = base64.b64decode(record['data']).decode('utf-8', 'replace').splitlines()
    line = max(1, min(line or 1, len(lines)))
    return ['{0:>4} | {1}'.format(i + 1, lines[i][:180])
            for i in range(max(0, line - 3), min(len(lines), line + 2))]



def lint(record, path):
    if record is None:
        return []
    python = Path(__file__).resolve().parent / '.venv' / 'bin' / 'python'
    command = [str(python), '-m', 'flake8', '--isolated', '--select=F821,F822,F823',
               '--format=%(row)d\t%(col)d\t%(code)s\t%(text)s', '--stdin-display-name', path, '-']
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        output, error = process.communicate(base64.b64decode(record['data']), timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise RuntimeError('lint timed out')
    if process.returncode not in (0, 1) or error:
        raise RuntimeError('lint did not complete')
    rows = []
    for line in output.decode('utf-8').splitlines():
        row, col, code, message = line.split('\t', 3)
        rows.append((int(row), int(col), code, message))
    return rows


def new_lint(before, after, path):
    old_lines = base64.b64decode(before['data']).splitlines() if before else []
    new_lines = base64.b64decode(after['data']).splitlines()
    mapping = {}
    for old, new, size in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_matching_blocks():
        mapping.update((old + i + 1, new + i + 1) for i in range(size))
    previous = {(mapping[row], col, code, message) for row, col, code, message in lint(before, path) if row in mapping}
    return [row for row in lint(after, path) if row not in previous]



def scope_context(record, line):
    """Qualified syntactic owner of a lint location, using the native AST."""
    tree = ast.parse(base64.b64decode(record['data']))
    found = []
    def visit(node, names):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            end = getattr(node, 'end_lineno', None) or max(getattr(n, 'lineno', 0) for n in ast.walk(node))
            if not start <= line <= end:
                return
            names = names + [node.name]
            found.append((names, node))
        for child in ast.iter_child_nodes(node):
            visit(child, names)
    visit(tree, [])
    if not found:
        return None
    names, node = max(found, key=lambda item: len(item[0]))
    text = '[scope] {0}; definition at L{1}'.format('.'.join(names), node.lineno)
    if hasattr(node, 'args'):
        args = node.args
        parameters = [a.arg for a in list(getattr(args, 'posonlyargs', [])) + args.args]
        if args.vararg:
            parameters.append('*' + args.vararg.arg)
        elif args.kwonlyargs:
            parameters.append('*')
        parameters.extend(a.arg for a in args.kwonlyargs)
        if args.kwarg:
            parameters.append('**' + args.kwarg.arg)
        text += '; parameters: ' + ', '.join(parameters)
    return text[:400]


def warn_lint(changed):
    remaining = 2
    for path, (before, after) in changed.items():
        if not path.endswith('.py') or after is None or 'data' not in after:
            continue
        if (before and 'data' not in before) or syntax(before, path) or syntax(after, path):
            continue
        try:
            warnings = new_lint(before, after, path)
        except (OSError, ValueError, RuntimeError):
            print('[edit warning] Lint unavailable for {0}; edit retained.'.format(json.dumps(path)))
            return
        for row, col, code, message in warnings[:remaining]:
            print('[edit warning] {0}:{1}:{2}: {3} {4}; edit retained.'.format(json.dumps(path), row, col, code, message))
            owner = scope_context(after, row)
            if owner:
                print(owner)
            print('\n'.join(context(after, row)))
            remaining -= 1
        if not remaining:
            return



def cancel_verification(state):
    """Discard a V job that may have observed transient rejected source.

    Preserve the pinned V implementation/index. Only signal its verified owned
    process group, and wait until its publisher can no longer write a result.
    """
    job_file, pid_file = state / 'job.json', state / 'pid'
    if not job_file.exists():
        return
    job = json.loads(job_file.read_text())
    if pid_file.exists():
        pid = int(pid_file.read_text())
        proc = Path('/proc') / str(pid)
        try:
            argv = proc.joinpath('cmdline').read_bytes().decode().split('\0')
            argv = [s for s in argv if s]
            owned = argv[-2:] == ['run', job['id']] and any(Path(s).name == 'related_tests.py' for s in argv)
            if owned and os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
                for _ in range(100):
                    try:
                        if proc.joinpath('stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                            break
                    except FileNotFoundError:
                        break
                    time.sleep(.01)
                else:
                    raise RuntimeError('verification publisher did not stop')
        except ProcessLookupError:
            pass
        except FileNotFoundError:
            pass
    # No live publisher remains for this owned job. New edits schedule anew.
    for name in ['job.json', 'pid', 'result.json', 'result.tmp']:
        path = state / name
        if path.exists():
            path.unlink()


def finish(folder):
    pending = folder / 'transaction.json'
    if not pending.exists():
        return 0
    state = json.loads(pending.read_text())
    if git('rev-parse', 'HEAD').decode().strip() != state['head']:
        raise ValueError('HEAD changed during command; automatic rollback unavailable')
    changed = {}
    errors = []
    for path in sorted(paths(state['head']) | set(state['files'])):
        before, after = original(state, path), read(path)
        if before == after:
            continue
        changed[path] = (before, after)
        if path.endswith('.py'):
            error = syntax(after, path)
            if error and syntax(before, path) is None:
                errors.append((path, error))
    if errors:
        cancel_verification(folder.parent / 'aci-tests')
        # Read/validate every restoration target before changing any of them.
        for path in changed:
            for parent in Path(path).parents:
                if parent.is_symlink():
                    raise ValueError('cannot restore through symlink: ' + path)
        for path, (before, _) in changed.items():
            restore(path, before)
        index = Path(os.fsdecode(git('rev-parse', '--git-path', 'index').strip()))
        if state['index'] is not None:
            index.write_bytes(base64.b64decode(state['index']))
        elif index.exists():
            index.unlink()
        print('[edit rejected] New Python compile error; all file changes from this command were restored. Earlier edits are preserved.')
        print('[edit] restored {0} changed paths'.format(len(changed)))
        for path, error in errors[:2]:
            print('{0}:{1}: {2}: {3}'.format(json.dumps(path), error['line'], error['type'], error['message']))
            before, after = changed[path]
            print('Rejected code:')
            print('\n'.join(context(after, error['line'])))
            print('Restored code (same line window):')
            print('\n'.join(context(before, error['line'])))
        if len(errors) > 2:
            print('[edit] {0} additional Python files had new compile errors'.format(len(errors) - 2))
    if not errors and os.environ.get('ACI_EDIT_LINT_WARN') == '1' and os.environ.get('ACI_GUARD_TERMINAL') != '1':
        warn_lint(changed)
    # Reuse the exact transaction delta in readback and test scheduling. Do not
    # rediscover edits with another worktree hash after accepting the command.
    (folder / 'changed-paths').write_bytes(b''.join(
        os.fsencode(path) + b'\0' for path in sorted(changed) if not errors))
    pending.unlink()
    return 1 if errors else 0


def begin(folder):
    # A killed shell may miss its EXIT trap. Validate that transaction before
    # allowing the next command or the runner's deadline patch recovery.
    finish(folder)
    (folder / 'changed-paths').write_bytes(b'')
    head = git('rev-parse', 'HEAD').decode().strip()
    index = Path(os.fsdecode(git('rev-parse', '--git-path', 'index').strip()))
    state = {'head': head, 'files': {p: read(p) for p in paths(head)},
             'index': base64.b64encode(index.read_bytes()).decode('ascii') if index.exists() else None}
    temporary = folder / 'transaction.tmp'
    temporary.write_text(json.dumps(state))
    temporary.replace(folder / 'transaction.json')
    return 0


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'read-command':
            command = read_command(sys.argv[2], sys.argv[3].splitlines() if len(sys.argv) > 3 else ())
            if command is not None:
                print(command)
            sys.exit(0 if command is not None else 1)
        folder = Path(sys.argv[2])
        folder.mkdir(parents=True, exist_ok=True)
        sys.exit(begin(folder) if sys.argv[1] == 'begin' else finish(folder))
    except Exception as error:
        print('[edit check unavailable] {0}: {1}'.format(type(error).__name__, error))
        sys.exit(70)
