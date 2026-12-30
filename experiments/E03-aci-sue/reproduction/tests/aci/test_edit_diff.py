"""Condition E' (tools/slcat/edit-diff): a command that changes tracked files also shows the change.

Host checks run `bash -c` with BASH_ENV=hook.sh in a temporary git repository, from a temporary
copy of the bundle with its own venv; commands that change no tracked file must print exactly
what they print without the hook. ACI_G_DOCKER=1 adds the SWE-bench container check with the
real startup command.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "tools/slcat/edit-diff"
EXTRA = ROOT / "src/minisweagent/config/extra"
SHOWN_CHARS = int(yaml.safe_load((EXTRA / "aci-obs-competition.yaml").read_text())["environment"]["env"]["ACI_OUTPUT_CHARS"])
SOURCE = "def f(x):\n    return x + 1\n\n\ndef g(y):\n    return y\n"


class EditReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aci-edit-")
        tmp = Path(self.tmp.name)
        self.bundle = tmp / "edit-diff"
        shutil.copytree(BUNDLE, self.bundle)
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.bundle / ".venv")], check=True)
        (tmp / "bin").mkdir()
        (tmp / "bin" / "python").symlink_to(sys.executable)   # the image's `python` (test interpreter)
        (tmp / "next.sh").write_text("")
        self.repo = tmp / "repo"
        self.repo.mkdir()
        (self.repo / "m.py").write_text(SOURCE)
        (self.repo / "notes.txt").write_text("hello\n")
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def sh(self, command, hook=True, limit=None):
        tmp = Path(self.tmp.name)
        env = {"PATH": f"{tmp / 'bin'}:/usr/bin:/bin", "HOME": str(tmp), "ACI_G_PATH": str(ROOT / "tools/slcat/search-grep")}
        if hook:
            env |= {"BASH_ENV": str(self.bundle / "hook.sh"), "ACI_NEXT_BASH_ENV": str(tmp / "next.sh")}
        if limit:
            env["ACI_OUTPUT_CHARS"] = str(limit)
        result = subprocess.run(["bash", "-c", command], cwd=self.repo, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=60)
        return result.stdout, result.returncode

    def test_edit_shows_diff_and_syntax(self):
        out, code = self.sh("sed -i 's/x + 1/x + 2/' m.py; exit 3")
        self.assertEqual(code, 3)
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(lines[0], "[edit] m.py: +1 -1 lines")
        self.assertIn("-    return x + 1", lines)
        self.assertIn("+    return x + 2", lines)
        self.assertEqual(lines[-1], "[syntax] m.py: OK")

    def test_syntax_error_is_reported_with_line(self):
        out, _ = self.sh("printf 'def f(x):\\n    return (x\\n' > m.py")
        self.assertIn("[syntax] m.py: line 2:", out)

    def test_each_report_shows_only_the_new_change(self):
        self.sh("sed -i 's/x + 1/x + 2/' m.py")
        out, _ = self.sh("sed -i 's/return y/return y * 2/' m.py")
        self.assertIn("+    return y * 2", out)
        self.assertNotIn("x + 1", out)
        out, _ = self.sh("git checkout -q m.py")                     # back to HEAD: the revert is shown
        self.assertIn("+    return x + 1", out)
        self.assertIn("-    return y * 2", out)

    def test_nested_shell_edit_reported_once(self):
        out, _ = self.sh("bash -c \"sed -i 's/hello/bye/' notes.txt\"; echo done")
        self.assertEqual(out.count("[edit] notes.txt"), 1)
        self.assertTrue(out.startswith("done\n"), out)

    def test_commands_without_tracked_changes_are_unchanged(self):
        self.sh("sed -i 's/x + 1/x + 2/' m.py")                      # an earlier, reported edit
        for command in ("cat m.py", "grep -n return m.py", "git diff", "git status --short", "false",
                        "echo x > scratch.py; python scratch.py", "python -c 'print(1)'",
                        "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && git diff HEAD",
                        "git add -N . && git diff --binary HEAD -- . ':!patch.txt'"):
            with self.subTest(command=command):
                self.assertEqual(self.sh(command), self.sh(command, hook=False))
                subprocess.run(["git", "reset", "-q"], cwd=self.repo, check=True)
                (self.repo / "scratch.py").unlink(missing_ok=True)

    def test_report_fits_shown_chars(self):
        big = "".join(f"def f{i}(x):\n    return x + {i}  # {'z' * 60}\n\n\n" for i in range(300))
        (self.repo / "m.py").write_text(big)
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qam", "big"], cwd=self.repo,
                       check=True)
        out, _ = self.sh("sed -i 's/return x + /return x - /' m.py", limit=SHOWN_CHARS)
        lines = out.rstrip("\n").split("\n")
        self.assertLessEqual(len(out), SHOWN_CHARS)
        self.assertEqual(lines[0], "[edit] m.py: +300 -300 lines")
        self.assertEqual(lines[-1], "[raw] git diff HEAD -- m.py")
        self.assertIn("[syntax] m.py: OK", lines)


class EditConfigTests(unittest.TestCase):
    def test_e_diff_is_baseline_plus_the_hook(self):
        from jinja2 import StrictUndefined, Template
        from minisweagent.config import get_config_from_spec
        from minisweagent.utils.serialize import recursive_merge

        merged = lambda c: recursive_merge(*(get_config_from_spec(str(s)) for s in
                                             ["swebench.yaml", EXTRA / "aci-common.yaml", EXTRA / f"aci-{c}.yaml"]))
        base, e = merged("baseline"), merged("e-diff")
        render = lambda c: Template(c["agent"]["system_template"], undefined=StrictUndefined).render(
            env=c["environment"]["env"])
        self.assertEqual(render(e), render(base))
        self.assertEqual(e["environment"]["env"]["ACI_NEXT_BASH_ENV"], base["environment"]["env"]["BASH_ENV"])
        self.assertEqual(e["environment"]["env"]["BASH_ENV"], "/root/aci-tools/edit-diff/hook.sh")
        for key in ("BASH_ENV", "ACI_NEXT_BASH_ENV"):
            e["environment"]["env"].pop(key)
            base["environment"]["env"].pop(key, None)
        self.assertEqual(e["environment"]["env"], base["environment"]["env"])
        self.assertEqual(e["run"], base["run"])


@unittest.skipUnless(os.environ.get("ACI_G_DOCKER") == "1", "set ACI_G_DOCKER=1 for the SWE-bench container check")
class EditContainerTests(unittest.TestCase):
    INSTANCE, BASE = "django__django-11790", "b1d6b35e146aea83b171c1b921178bbaae2795ed"

    @classmethod
    def setUpClass(cls):
        from tests.aci.condition_container import Container
        cls.container = Container(cls.INSTANCE, cls.BASE, condition="e-diff")

    @classmethod
    def tearDownClass(cls):
        cls.container.close()

    def test_edit_report_in_container(self):
        run = self.container.run
        before = run("git status --short; cat django/forms/fields.py | head -3")
        out = run("sed -i 's/^import copy$/import copy  # e-diff check/' django/forms/fields.py")
        self.assertEqual(out["returncode"], 0)
        self.assertIn("[edit] django/forms/fields.py: +1 -1 lines", out["output"])
        self.assertIn("[syntax] django/forms/fields.py: OK", out["output"])
        broken = run("echo 'def broken(:' >> django/forms/fields.py")
        self.assertIn("[syntax] django/forms/fields.py: line", broken["output"])
        self.assertEqual(run("git checkout -q django/forms/fields.py; git status --short; "
                             "cat django/forms/fields.py | head -3")["output"].split("[edit]")[0], before["output"])
        patch = run("git add -N . && git diff --binary HEAD -- . ':!patch.txt'")
        self.assertEqual(patch["output"], "")


if __name__ == "__main__":
    unittest.main()
