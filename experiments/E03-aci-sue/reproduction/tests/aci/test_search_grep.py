"""Minimal search augmentation: source fidelity, budget and GNU shell semantics."""
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / 'tools/slcat/search-grep'
spec = importlib.util.spec_from_file_location('grep_dispatch', BUNDLE / 'grep_dispatch.py')
grep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grep)


class SearchGrepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='minimal-grep-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bundle = self.root / 'bundle'
        (bundle / 'bin').mkdir(parents=True)
        (bundle / '.venv/bin').mkdir(parents=True)
        for name in ['bin/grep', 'grep_dispatch.py', 'observe.py']:
            shutil.copy2(BUNDLE / name, bundle / name)
        (bundle / '.venv/bin/python').symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=f'{bundle}/bin:/usr/bin:/bin')
        self.env.pop('ACI_GREP_RAW', None)
        self.env['ACI_OUTPUT_CHARS'] = '5000'
        self.source = ('@decorate\nclass Outer:\n    async def method(self):\n'
                       '        def inner():\n            target = 1\n            return target\n'
                       '        return inner()\n')
        (self.root / 'm.py').write_text(self.source)

    def sh(self, command, raw=False):
        env = dict(self.env)
        if raw:
            env['ACI_GREP_RAW'] = '1'
        result = subprocess.run(['bash', '-c', 'export ACI_GREP_ROOT_PID=$$; ' + command],
                                cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return result.stdout.decode(), result.stderr.decode(), result.returncode

    def guarded(self, command, raw=False):
        prefix = 'exec 3>&1; exec > guard-output; export ACI_SYNTAX_GUARD=1 ACI_EDIT_REPORT_PID=$$; '
        return self.sh(prefix + command + '; exec 1>&3; cat guard-output', raw=raw)

    def observed(self, command):
        return subprocess.run([sys.executable, str(self.root / 'bundle/observe.py'), 'bash', '-c', command],
                              cwd=self.root, env=self.env, capture_output=True, text=True)

    def test_interpreter_bootstrap_preserves_startup_and_loads_shell_hook_once(self):
        hook = self.root / 'startup.sh'
        hook.write_text('if [ -z "${ACI_TEST_HOOK:-}" ]; then\n'
                        '  export ACI_TEST_HOOK=1\n'
                        '  printf "shell-hook:%s\\n" "$BASH_EXECUTION_STRING"\nfi\n')
        env = dict(self.env, BASH_ENV=str(hook))
        for name in ('SSH_CLIENT', 'SSH2_CLIENT', 'ACI_TEST_HOOK'):
            env.pop(name, None)
        for installed in (False, True):
            bundle = self.root / ('bundle' if installed else 'not-installed')
            result = subprocess.run(['/bin/sh', str(BUNDLE / 'observe.sh'), 'bash', '-c', 'echo setup'],
                cwd=self.root, env=dict(env, ACI_GREP_BUNDLE=str(bundle)),
                capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual((result.stdout, result.stderr, result.returncode), ('shell-hook:echo setup\nsetup\n', '', 0))
        result = subprocess.run(['/bin/sh', str(BUNDLE / 'observe.sh'), 'bash', '-c', 'grep target m.py | head -1'],
            cwd=self.root, env=dict(env, ACI_GREP_BUNDLE=str(self.root / 'bundle')),
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(result.stdout.count('shell-hook:'), 1)
        self.assertIn('5:            target = 1', result.stdout)

    def test_final_pipeline_output_gets_only_surviving_matches(self):
        for command in ['grep -n target m.py | head -n 1',
                        'cat m.py | grep -n target | head -1',
                        'cat m.py | grep target | head -1',
                        'grep target m.py | grep "=" | tail -n 1']:
            with self.subTest(command=command):
                result = self.observed(command)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertIn('5:            target = 1', result.stdout)
                self.assertIn('4-        def inner():', result.stdout)
                self.assertNotIn('6:', result.stdout)

    def test_unknown_pipeline_and_shell_consumers_keep_native_bytes_and_status(self):
        for command in ['grep target m.py | wc -l', 'cat m.py | grep missing',
                        'grep target m.py > out; cat out',
                        'value=$(grep target m.py); printf "%s\\n" "$value"',
                        'grep target m.py | head -c 7',
                        'grep target m.py | head -1; printf "%s" "${PIPESTATUS[*]}"']:
            result = self.observed(command)
            self.assertEqual((result.stdout, result.stderr, result.returncode), self.sh(command, raw=True), command)

    def test_recursive_project_scope_excludes_internal_ignored_and_external_copies(self):
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        (self.root / '.gitignore').write_text('bundle/\nignored/\n')
        for path in ['.git/aci-edit-shadow/copy.py', 'ignored/copy.py']:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('def shadow():\n    target = 99\n')
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside) / 'external.py'
            external.write_text('target = 99\n')
            (self.root / 'external.py').symlink_to(external)
            for command in ['grep -rn target .', 'grep -rn target . | head -20']:
                result = self.observed(command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('target = 1', result.stdout)
                self.assertNotIn('target = 99', result.stdout)
                self.assertNotIn('aci-edit-shadow', result.stdout)

    def test_ambiguous_unnumbered_rows_are_not_assigned_an_invented_location(self):
        (self.root / 'm.py').write_text('def first():\n    target = 1\ndef second():\n    target = 1\n')
        result = self.observed('cat m.py | grep target | head -1')
        self.assertEqual(result.stdout, '    target = 1\n')

    def test_scoped_recursive_grep_preserves_filters_and_native_output_modes(self):
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        (self.root / '.gitignore').write_text('bundle/\n')
        (self.root / 'skip').mkdir()
        (self.root / 'skip/other.py').write_text('target = 99\n')
        (self.root / 'alias.py').symlink_to(self.root / 'm.py')
        for flags in ['-rnl --exclude-dir=skip', '-rnc --exclude=other.py',
                      '-rnh --include=m.py', '-rn --exclude-dir=skip', '-Rn --exclude-dir=skip', '-rq']:
            # Raw search also visits the untracked tool bundle. Restrict both
            # commands identically so this checks flag semantics alone.
            command = 'grep ' + flags + ' --exclude-dir=bundle --exclude-dir=.git target . | cat'
            out, err, code = self.sh(command)
            raw, rawerr, rawcode = self.sh(command, raw=True)
            # GNU does not specify filesystem iteration order.
            self.assertEqual((sorted(out.splitlines()), err, code), (sorted(raw.splitlines()), rawerr, rawcode), flags)

    def test_compile_guard_capture_keeps_structural_search(self):
        for command in ['grep -n target m.py', "bash -c 'grep -n target m.py'"]:
            out, err, code = self.guarded(command)
            self.assertEqual((err, code), ('', 0))
            self.assertIn('[scope lines', out)
            self.assertIn('5:            target = 1', out)

    def test_compile_guard_preserves_user_pipes_and_redirections(self):
        for command in ['grep -n target m.py | cat',
                        'grep -n target m.py > redirected; cat redirected',
                        'value=$(grep -n target m.py); printf "%s\\n" "$value"']:
            self.assertEqual(self.guarded(command), self.guarded(command, raw=True), command)

    def test_regular_output_without_guard_keeps_gnu_format(self):
        command = 'exec 3>&1; exec > ordinary-output; grep -n target m.py; exec 1>&3; cat ordinary-output'
        self.assertEqual(self.sh(command), self.sh(command, raw=True))

    def test_real_matches_keep_current_statement_and_owner(self):
        out, err, code = self.sh('grep -n "target =" m.py')
        self.assertEqual((err, code), ('', 0))
        self.assertIn('4-        def inner():', out)
        self.assertNotIn('return target', out)
        self.assertNotIn('class Outer', out)
        self.assertIn('5:            target = 1', out)
        (self.root / 'm.py').write_text(self.source.replace('target = 1', 'target = 2'))
        self.assertIn('5:            target = 2', self.sh('grep target m.py')[0])

    def test_source_rows_are_exact_and_not_duplicated(self):
        out, _, _ = self.sh('grep target m.py')
        rows = [m for line in out.splitlines() if (m := re.match(r'^(\d+)[:-](.*)$', line))]
        self.assertEqual(len(rows), len({m[1] for m in rows}))
        for row in rows:
            self.assertEqual(row[2], self.source.splitlines()[int(row[1]) - 1])

    def test_small_scope_fits_when_parent_does_not(self):
        text = 'def f():\n    if ready:\n        target = 1\n        use(target)\n' + '    filler = "' + 'x' * 6000 + '"\n'
        (self.root / 'm.py').write_text(text)
        out, _, _ = self.sh('grep "target =" m.py')
        self.assertIn('2-    if ready:', out)
        self.assertIn('4-        use(target)', out)
        self.assertNotIn('filler', out)
        self.assertLessEqual(len(out), 5000)

    def test_large_definition_keeps_signature_and_body_with_explicit_gaps(self):
        source = ('@decorate\ndef large(value,\n          option=None):\n'
                  '    """' + 'documentation ' * 600 + '"""\n'
                  '    prepared = normalize(value)\n'
                  '    if option:\n        return prepared\n'
                  '    return value\n')
        (self.root / 'm.py').write_text(source)
        out, _, code = self.sh('grep "def large" m.py')
        self.assertEqual(code, 0)
        self.assertIn('1-@decorate', out)
        self.assertIn('3-          option=None):', out)
        self.assertIn('5-    prepared = normalize(value)', out)
        self.assertIn('8-    return value', out)
        self.assertIn('[scope lines 1-8, partial; omitted lines 4-4]', out)
        self.assertLessEqual(len(out), 5000)
        for line in out.splitlines():
            if row := re.match(r'^(\d+)[:-](.*)$', line):
                self.assertEqual(row[2], source.splitlines()[int(row[1]) - 1])

    def test_partial_definition_does_not_expand_outer_class(self):
        source = ('class Outer:\n    def target(self):\n        """' + 'x' * 6000 +
                  '"""\n        return 1\n    def unrelated(self):\n        return 2\n')
        (self.root / 'm.py').write_text(source)
        out, _, _ = self.sh('grep "def target" m.py')
        self.assertIn('4-        return 1', out)
        self.assertNotIn('unrelated', out)
        self.assertLessEqual(len(out), 5000)

    def test_exact_definition_gets_context_before_prefix_matches(self):
        source = ('class TargetHelper:\n    """' + 'helper_docs ' * 180 +
                  '"""\n    helper = True\n\nclass Target:\n    """' + 'target_docs ' * 250 + '"""\n    useful = 42\n')
        (self.root / 'm.py').write_text(source)
        out, _, _ = self.sh('grep "class Target" m.py')
        self.assertIn('5:class Target:', out)
        self.assertEqual(out.count('target_docs'), 250)
        self.assertIn('7-    useful = 42', out)
        self.assertLessEqual(len(out), 5000)

    def test_multiple_files_get_context_even_after_large_first_result(self):
        for name in ['a.py', 'b.py', 'c.py']:
            (self.root / name).write_text('def target(value):\n    """' + 'docs ' * 700 +
                                          '"""\n    return value + 1\n')
        for order in ['a.py b.py c.py', 'c.py b.py a.py']:
            out, _, _ = self.sh('grep "def target" ' + order)
            self.assertEqual(out.count('3-    return value + 1'), 3)
            self.assertLessEqual(len(out), 5000)

    def test_decorated_multiline_signature_is_preserved(self):
        (self.root / 'm.py').write_text('@decorate\nasync def target(\n    value,\n):\n    return value\n')
        out, _, _ = self.sh('grep "def target" m.py')
        self.assertIn('1-@decorate', out)
        self.assertIn('4-):', out)
        self.assertIn('5-    return value', out)

    def test_field_search_does_not_expand_unrelated_class_methods(self):
        (self.root / 'm.py').write_text('class Report:\n    template = "target"\n'
            '    def unrelated(self):\n        return "unrelated payload"\n')
        out, _, _ = self.sh('grep "template =" m.py')
        self.assertIn('1-class Report:', out)
        self.assertIn('2:    template = "target"', out)
        self.assertNotIn('unrelated', out)

    def test_body_search_retains_condition_and_owner_signature(self):
        (self.root / 'm.py').write_text('def process(value):\n    setup()\n'
            '    if value is None:\n        raise ValueError("target error")\n    unrelated()\n')
        out, _, _ = self.sh('grep "target error" m.py')
        self.assertIn('1-def process(value):', out)
        self.assertIn('3-    if value is None:', out)
        self.assertNotIn('unrelated()', out)

    def test_call_search_keeps_multiline_statement_without_sibling_registrations(self):
        (self.root / 'm.py').write_text('class Database:\n    def connect(self):\n'
            '        connection = open_connection()\n'
            '        connection.register(\n            "date_cast", cast_date,\n        )\n'
            '        connection.register("unrelated", unrelated)\n        return connection\n')
        out, _, _ = self.sh('grep date_cast m.py')
        self.assertIn('2-    def connect(self):', out)
        self.assertIn('4-        connection.register(', out)
        self.assertIn('6-        )', out)
        self.assertNotIn('unrelated', out)
        self.assertNotIn('open_connection()', out)
        full, _, _ = self.sh('grep "def connect" m.py')
        self.assertIn('open_connection()', full)
        self.assertIn('unrelated', full)

    def test_broad_class_search_shows_declarations_without_filling_with_members(self):
        (self.root / 'm.py').write_text('class FirstDocumenter:\n    irrelevant = 1\n'
            'class SecondDocumenter:\n    unrelated = 2\n')
        out, _, _ = self.sh('grep "class .*Documenter" m.py')
        self.assertIn('1:class FirstDocumenter:', out)
        self.assertIn('3:class SecondDocumenter:', out)
        self.assertNotIn('irrelevant', out)
        self.assertNotIn('unrelated', out)

    def test_budget_preserves_matches_before_expansion(self):
        (self.root / 'm.py').write_text(''.join(f'def f{i}():\n    target = {i}\n\n' for i in range(100)))
        out, _, _ = self.sh('grep target m.py')
        self.assertEqual(sum(bool(re.match(r'^\d+:', line)) for line in out.splitlines()), 100)
        self.assertLessEqual(len(out), 5000)

    def test_omissions_have_raw_hint_and_fit_budget(self):
        (self.root / 'm.py').write_text(''.join(f'target_{i} = "' + '한' * 220 + '"\n' for i in range(100)))
        out, _, _ = self.sh('grep target m.py')
        self.assertTrue(out.rstrip().endswith('for the original output.'))
        self.assertLessEqual(len(out), 5000)

    def test_invalid_python_and_non_python_keep_matching_rows(self):
        for name, text in [('broken.py', 'def broken(:\n    target = 1\n'),
                           ('notes.txt', 'hello\ntarget text\n')]:
            (self.root / name).write_text(text)
            out, _, code = self.sh(f'grep target {name}')
            self.assertEqual(code, 0)
            self.assertIn('2:' + text.splitlines()[1], out)
            self.assertNotIn(', complete]', out)

    def test_no_repository_widening_suggestions_or_file_filtering(self):
        (self.root / 'elsewhere.py').write_text('def missing_name():\n    return 1\n')
        self.assertEqual(self.sh('grep missing_name m.py'), ('', '', 1))
        (self.root / 'test_m.py').write_text('target = 2\n')
        out, _, _ = self.sh('grep target m.py test_m.py')
        self.assertIn('<file>test_m.py</file>', out)

    def test_gnu_behavior_for_pipes_redirection_context_and_special_options(self):
        commands = ['grep target m.py | head -n 1', 'grep target m.py | wc -l',
                    'grep target m.py | grep return', 'cat m.py | grep target',
                    'x=$(grep target m.py); echo "$x"', 'grep target m.py > out; cat out',
                    'grep -A1 target m.py', 'grep -B1 target m.py', 'grep -C2 target m.py',
                    'grep -l target m.py', 'grep -c target m.py', 'grep -o target m.py',
                    'grep -q target m.py', 'grep -v target m.py',
                    'grep --color=always target m.py', 'grep -Q target m.py',
                    'grep target missing.py', 'grep target m.py missing.py',
                    'grep "[" m.py', 'grep missing_name m.py']
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.sh(command), self.sh(command, raw=True))

    def test_binary_output_and_unusual_filenames(self):
        (self.root / 'binary').write_bytes(b'\0target\n')
        self.assertEqual(self.sh('grep target binary'), self.sh('grep target binary', raw=True))
        (self.root / 'a:b file.py').write_text('target = 1\n')
        out, _, code = self.sh("grep target 'a:b file.py'")
        self.assertEqual(code, 0)
        self.assertIn('<file>a:b file.py</file>', out)


if __name__ == '__main__':
    unittest.main()
