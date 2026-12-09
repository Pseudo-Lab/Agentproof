"""Read-only evaluator snapshot, run with the task image's native Python.

No output from this helper is passed to the solving model. Keep Python 3.5 syntax.
"""
import base64
import hashlib
import json
import os
import subprocess
import sys


def git(*args):
    return subprocess.check_output(['git', '--no-optional-locks'] + list(args))


def blob(data, path):
    if data is None:
        return None
    result = {'sha256': hashlib.sha256(data).hexdigest(),
              'base64': base64.b64encode(data).decode('ascii')}
    if path.endswith('.py'):
        try:
            compile(data, path, 'exec')
            result['syntax'] = {'valid': True}
        except (SyntaxError, ValueError, TypeError) as error:
            result['syntax'] = {'valid': False, 'type': type(error).__name__,
                                'line': getattr(error, 'lineno', None), 'message': str(error)}
    return result


def capture():
    paths = set(git('diff', '--name-only', '-z', 'HEAD').split(b'\0'))
    untracked = set(git('ls-files', '--others', '--exclude-standard', '-z').split(b'\0'))
    paths.update(untracked)
    paths.discard(b'')
    # The native submit command writes this transport artifact, not source.
    paths.discard(b'patch.txt')
    files = {}
    patch = git('diff', '--binary', '--no-ext-diff', 'HEAD', '--', '.', ':!patch.txt')
    for raw in sorted(paths):
        path = os.fsdecode(raw)
        old = subprocess.Popen(['git', 'show', 'HEAD:' + path], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
        before, _ = old.communicate()
        before = before if old.returncode == 0 else None
        after = open(path, 'rb').read() if os.path.isfile(path) and not os.path.islink(path) else None
        files[path] = {'base': blob(before, path), 'current': blob(after, path),
                       'symlink': os.readlink(path) if os.path.islink(path) else None}
        if raw in untracked and after is not None:
            diff = subprocess.Popen(['git', 'diff', '--binary', '--no-index', '--', '/dev/null', path],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            output, error = diff.communicate()
            if diff.returncode not in (0, 1):
                raise RuntimeError(error.decode('utf-8', 'replace'))
            patch += output
    return {'head': git('rev-parse', 'HEAD').decode().strip(), 'files': files,
            'patch': patch.decode('utf-8', 'surrogateescape'), 'python': sys.version}


if __name__ == '__main__':
    print(json.dumps(capture(), ensure_ascii=True))
