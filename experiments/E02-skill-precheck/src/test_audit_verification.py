import tempfile
import unittest
from pathlib import Path

import audit_verification as A
import tasks as T


class VerificationTests(unittest.TestCase):
    def sample(self, task, seed):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        ws = T.build_workspace(task, "E1", "L3", seed, Path(temp.name) / "ws")
        T.solve(task, "E0", ws, "oracle")
        return ws, (ws / T.OUTPUT_FILE[task]).read_text()

    def test_environment_swap_keeps_input_and_candidate_fixed(self):
        for task in T.TASKS:
            with self.subTest(task=task):
                ws, text = self.sample(task, 2026111003)
                self.assertEqual(A.probes(task, ws, text), (True, False))
                (ws / T.EVIDENCE_PATH[task]).write_text(T._evidence_text(task, "E0"))
                self.assertEqual(A.probes(task, ws, text), (True, True))

    def test_same_last_day_can_hide_timezone_error(self):
        ws, text = self.sample("events", 2026122255)
        self.assertEqual(A.probes("events", ws, text), (True, True))
        self.assertEqual(A.grade_pair("events", "E1", 2026122255, ws, text), (False, True))

    def test_probes_are_not_complete_graders(self):
        ws, text = self.sample("csv", 2026111003)
        T.solve("csv", "E1", ws, "oracle")
        rows = (ws / T.OUTPUT_FILE["csv"]).read_text().splitlines()
        rows[2] = "M002,0.000"
        edited = "\n".join(rows)
        self.assertEqual(A.probes("csv", ws, edited), (True, True))
        self.assertEqual(A.grade_pair("csv", "E1", 2026111003, ws, edited), (False, False))
