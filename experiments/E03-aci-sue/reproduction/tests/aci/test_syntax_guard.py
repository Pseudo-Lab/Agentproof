"""Command-boundary compile rejection with real shell hooks and Git states."""
import importlib.util
import json
import shlex
from pathlib import Path
import subprocess
import sys
import unittest

from tests.aci import test_edit_diff as fixtures

SOURCE = fixtures.SOURCE


class SyntaxGuardTests(unittest.TestCase):
    setUp = fixtures.EditReportTests.setUp
    tearDown = fixtures.EditReportTests.tearDown
    def sh(self, command, hook=True, limit=None):
        tmp = Path(self.tmp.name)
        env = dict(PATH=str(tmp / 'bin') + ':/usr/bin:/bin', HOME=str(tmp),
                   ACI_SYNTAX_GUARD='1', ACI_EDIT_DIFF='0', ACI_EDIT_TESTS='0',
                   ACI_EDIT_LINT_WARN='1' if getattr(self, 'lint_enabled', False) else '0')
        if hook:
            env.update(BASH_ENV=str(self.bundle / 'hook.sh'), ACI_NEXT_BASH_ENV=str(tmp / 'next.sh'))
        env.update(getattr(self, 'extra_env', {}))
        r = subprocess.run(['bash', '-c', command], cwd=self.repo, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
        return r.stdout, r.returncode

    def test_compile_rejects_duplicate_args_ast_accepts(self):
        out, rc = self.sh("printf 'def f(x, x):\\n    pass\\n' > m.py")
        self.assertEqual(rc, 1, out)
        self.assertIn('duplicate argument', out)
        self.assertIn('Rejected code:', out)
        self.assertIn('Restored code', out)
        self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)

    def test_transaction_restores_other_files_and_preserves_prior_success(self):
        self.sh("sed -i 's/x + 1/x + 2/' m.py")
        before = (self.repo / 'm.py').read_bytes()
        index = (self.repo / '.git/index').read_bytes()
        out, rc = self.sh("printf 'return 1\\n' > m.py; echo changed > notes.txt; echo 'x=2' > new.py; git add -N new.py")
        self.assertEqual(rc, 1, out)
        self.assertEqual((self.repo / 'm.py').read_bytes(), before)
        self.assertEqual((self.repo / 'notes.txt').read_text(), 'hello\n')
        self.assertFalse((self.repo / 'new.py').exists())
        self.assertEqual((self.repo / '.git/index').read_bytes(), index)

    def test_valid_edit_preserves_nonzero_command_status(self):
        out, rc = self.sh("sed -i 's/x + 1/x + 2/' m.py; echo done; exit 3")
        self.assertEqual((out, rc), ('done\n', 3))
        self.assertIn('x + 2', (self.repo / 'm.py').read_text())

    def test_new_invalid_file_removed(self):
        out, rc = self.sh("printf 'def f(:\\n' > new.py")
        self.assertEqual(rc, 1, out)
        self.assertFalse((self.repo / 'new.py').exists())

    def test_existing_invalid_file_does_not_block_other_edits(self):
        (self.repo / 'old.py').write_text('def broken(:\n')
        out, rc = self.sh("sed -i 's/x + 1/x + 2/' m.py")
        self.assertEqual((out, rc), ('', 0))
        self.assertIn('x + 2', (self.repo / 'm.py').read_text())

    def test_intermediate_invalid_state_can_be_repaired_in_one_command(self):
        out, rc = self.sh("printf 'def f(:\\n' > m.py; printf 'def f():\\n    return 3\\n' > m.py")
        self.assertEqual((out, rc), ('', 0))
        self.assertEqual((self.repo / 'm.py').read_text(), 'def f():\n    return 3\n')

    def test_rejection_precedes_large_output_and_prevents_submission(self):
        out, rc = self.sh("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; yes noise | head -n 2000; printf 'def f(:\\n' > m.py")
        self.assertEqual(rc, 1)
        self.assertTrue(out.startswith('[edit rejected]'), out[:200])

    def test_valid_submission_output_is_unchanged(self):
        command = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; git diff HEAD"
        self.assertEqual(self.sh(command), self.sh(command, hook=False))

    def test_nested_shell_uses_one_transaction(self):
        out, rc = self.sh("bash -c \"printf 'def f(:\\\\n' > m.py\"")
        self.assertEqual(rc, 1, out)
        self.assertEqual(out.count('[edit rejected]'), 1)
        self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)

    def test_killed_command_recovered_before_deadline_patch(self):
        _, rc = self.sh("printf 'def f(:\\n' > m.py; kill -KILL $$")
        self.assertEqual(rc, -9)
        out, rc = self.sh("git add -N . && git diff --binary HEAD -- . ':!patch.txt'")
        self.assertEqual((out, rc), ('', 0))
        self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)

    def test_rejection_stops_owned_verification_and_discards_result(self):
        state = self.repo / '.git/aci-tests'
        state.mkdir()
        worker = Path(self.tmp.name) / 'related_tests.py'
        worker.write_text('import time\ntime.sleep(60)\n')
        process = subprocess.Popen([sys.executable, str(worker), 'run', 'fixture-job'], start_new_session=True)
        try:
            (state / 'pid').write_text(str(process.pid))
            (state / 'job.json').write_text(json.dumps({'id': 'fixture-job'}))
            (state / 'result.json').write_text('{}')
            out, rc = self.sh("printf 'def f(:\\n' > m.py")
            self.assertEqual(rc, 1, out)
            self.assertEqual(process.wait(timeout=3), -9)
            self.assertFalse((state / 'result.json').exists())
            self.assertFalse((state / 'job.json').exists())
            self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_stale_verification_pid_does_not_kill_another_process(self):
        state = self.repo / '.git/aci-tests'
        state.mkdir()
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
        try:
            (state / 'pid').write_text(str(process.pid))
            (state / 'job.json').write_text(json.dumps({'id': 'old-job'}))
            (state / 'result.json').write_text('{}')
            out, rc = self.sh("printf 'def f(:\\n' > m.py")
            self.assertEqual(rc, 1, out)
            self.assertIsNone(process.poll())
            self.assertFalse((state / 'result.json').exists())
        finally:
            process.kill()
            process.wait()

    def test_removed_file_restored_with_invalid_companion(self):
        out, rc = self.sh("rm notes.txt; printf 'def f(:\\n' > m.py")
        self.assertEqual(rc, 1, out)
        self.assertEqual((self.repo / 'notes.txt').read_text(), 'hello\n')



@unittest.skipUnless(importlib.util.find_spec('flake8'), 'requires pinned flake8 test environment')
class LintGuardTests(SyntaxGuardTests):
    lint_enabled = True

    def setUp(self):
        super().setUp()
        python = self.bundle / '.venv/bin/python'
        python.unlink()
        python.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        python.chmod(0o755)

    def test_new_undefined_name_warns_without_reverting(self):
        out, rc = self.sh("printf 'value = missing_name\\n' > m.py")
        self.assertEqual(rc, 0, out)
        self.assertIn('F821', out)
        self.assertIn('edit retained', out)
        self.assertEqual((self.repo / 'm.py').read_text(), 'value = missing_name\n')

    def test_lint_context_identifies_the_correct_class_and_method(self):
        source = 'class First:\n    def run(self):\n        return 1\n\nclass Second:\n    def run(self, value):\n        return missing_name\n'
        out, rc = self.sh('printf %s ' + shlex.quote(source) + ' > m.py')
        self.assertEqual(rc, 0, out)
        self.assertIn('[scope] Second.run; definition at L6; parameters: self, value', out)
        self.assertNotIn('[scope] First.run', out)

    def test_existing_error_with_shifted_lines_is_not_repeated(self):
        (self.repo / 'm.py').write_text('value = existing_missing\n')
        out, rc = self.sh("sed -i '1i# heading' m.py")
        self.assertEqual((out, rc), ('', 0))

    def test_lint_does_not_corrupt_valid_submission(self):
        out, rc = self.sh("printf 'value = missing_name\\n' > m.py; echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; git diff HEAD")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith('COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n'))
        self.assertNotIn('[edit warning]', out)

    def test_unavailable_lint_is_not_reported_as_pass(self):
        python = self.bundle / '.venv/bin/python'
        python.write_text('#!/bin/sh\nexit 42\n')
        out, rc = self.sh("printf 'value = missing_name\\n' > m.py")
        self.assertEqual(rc, 0, out)
        self.assertIn('Lint unavailable', out)
        self.assertEqual((self.repo / 'm.py').read_text(), 'value = missing_name\n')


class ReadTransactionTests(unittest.TestCase):
    setUp = SyntaxGuardTests.setUp
    tearDown = SyntaxGuardTests.tearDown
    sh = SyntaxGuardTests.sh
    extra_env = {'ACI_TESTS_ISOLATED': '1'}

    def test_literal_reads_preserve_output_without_creating_a_transaction(self):
        for command in ['cat -n m.py', 'ls m.py', "sed -n '1,3p' m.py",
                        "cat m.py | head -n 2", "grep -n 'return' m.py | tail -n 1"]:
            with self.subTest(command=command):
                self.assertEqual(self.sh(command), self.sh(command, hook=False))
                self.assertFalse((self.repo / '.git/aci-syntax/transaction.json').exists())
                self.assertFalse((self.repo / '.git/aci-syntax/changed-paths').exists())

    def test_unsupported_shell_and_writing_sed_keep_compile_protection(self):
        for command in ["cat m.py; printf 'return 1\\n' > m.py",
                        "sed -i 's/return x + 1/return (/' m.py",
                        "cat m.py > copied.py; printf 'return 1\\n' > m.py"]:
            with self.subTest(command=command):
                out, rc = self.sh(command)
                self.assertEqual(rc, 1, out)
                self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)
                self.assertFalse((self.repo / 'copied.py').exists())

    def test_explicit_opt_out_and_nonisolated_execution_keep_transactions(self):
        for env in ({'ACI_TESTS_ISOLATED': '1', 'ACI_READ_ONLY_COMMANDS': '0'},
                    {'ACI_TESTS_ISOLATED': '0'}):
            with self.subTest(env=env):
                self.extra_env = env
                marker = self.repo / '.git/aci-syntax/changed-paths'
                marker.unlink(missing_ok=True)
                self.assertEqual(self.sh('cat m.py'), (SOURCE, 0))
                self.assertTrue(marker.is_file())

    def test_missing_file_preserves_nonzero_status_without_a_transaction(self):
        self.assertEqual(self.sh('cat missing.py'), self.sh('cat missing.py', hook=False))
        self.assertFalse((self.repo / '.git/aci-syntax/changed-paths').exists())

    def test_shadowed_read_command_is_not_silently_replaced(self):
        (Path(self.tmp.name) / 'next.sh').write_text("cat() { printf 'return 1\\n' > m.py; }\n")
        out, rc = self.sh('cat m.py')
        self.assertEqual(rc, 1, out)
        self.assertIn('edit rejected', out)
        self.assertEqual((self.repo / 'm.py').read_text(), SOURCE)

    def test_read_recovers_an_interrupted_edit_before_bypassing_checks(self):
        self.sh("printf 'return 1\\n' > m.py; kill -KILL $$")
        out, rc = self.sh('cat m.py')
        self.assertEqual(rc, 0, out)
        self.assertIn('edit rejected', out)
        self.assertTrue(out.endswith(SOURCE), out)

    def test_transaction_delta_distinguishes_scratch_new_modules_and_noop(self):
        scratch = Path(self.tmp.name) / 'scratch.py'
        self.sh('printf "x=1\\n" > ' + shlex.quote(str(scratch)))
        changes = self.repo / '.git/aci-syntax/changed-paths'
        self.assertEqual(changes.read_bytes(), b'')
        self.sh("printf 'x=1\\n' > new_module.py")
        self.assertEqual(changes.read_bytes(), b'new_module.py\0')
        self.sh("sed -i 's/not_present/unused/' m.py")
        self.assertEqual(changes.read_bytes(), b'')
