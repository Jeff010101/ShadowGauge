import subprocess
import tempfile
import unittest
from pathlib import Path

from shadowgauge import pilot_store
from shadowgauge.demo import config, fixture
from shadowgauge.integrations import install, load, profile
from shadowgauge.pilot import Worker

SOURCE = "def f():\n    return 0\n"
EDITED = "def f():\n    return 1\n"
TASK = "Make f return 1 in a.py"


class WorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "app"
        self.root.mkdir()
        self.file = self.root / "a.py"
        self.file.write_text(SOURCE)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "a.py"], cwd=self.root, check=True, stderr=subprocess.PIPE)
        self.folder = profile(self.base, self.root, "vscode")
        self.api.script.requests.clear()
        self.api.script.responses = {
            "ok": {
                "summary": "return 1",
                "edits": [{"path": "a.py", "before": "return 0", "after": "return 1"}],
            }
        }
        self.install()

    def install(self, **updates):
        cfg = config(self.root, self.api)
        cfg.update(
            client="vscode",
            pilot="hybrid",
            strategy="execute",
            allow=["*"],
            all_tasks=True,
            limit=0,
            budget=3,
        )
        cfg.update(updates)
        entry = Path(__file__).resolve().parents[1] / "sg.py"
        install(self.folder, entry, cfg, hook=True)
        self.worker = Worker(self.folder)
        self.ticket = pilot_store.assign(
            self.folder, load(self.folder), "session-abc", "implement", None
        )
        self.assertTrue(self.ticket)

    def test_read_only_rejects_target(self):
        with self.assertRaisesRegex(ValueError, "invalid_scope"):
            self.worker.work(self.ticket, "review", TASK, ["a.py"], ["a.py"])
        self.assertEqual(self.api.script.requests, [])

    def test_followup_exact_edit_and_verify(self):
        result = self.worker.work(self.ticket, "implement", TASK, ["a.py"], ["a.py"])
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(self.file.read_text(), SOURCE)
        ref = result["ref"]
        self.assertFalse(self.worker.verify(self.ticket, ref, ["a.py"])["verified"])
        self.file.write_text(EDITED)
        self.assertTrue(self.worker.verify(self.ticket, ref, ["a.py"])["verified"])

    def test_stale_file_not_verified(self):
        result = self.worker.work(self.ticket, "implement", TASK, ["a.py"], ["a.py"])
        self.file.write_text("def f():\n    return 2\n")
        self.assertFalse(self.worker.verify(self.ticket, result["ref"], ["a.py"])["verified"])

    def test_quota(self):
        for i in range(2):
            self.worker.work(self.ticket, "implement", TASK + str(i), ["a.py"], ["a.py"])
        self.worker.work(self.ticket, "implement", TASK, ["a.py"], ["a.py"])
        with self.assertRaisesRegex(ValueError, "session_limit"):
            self.worker.work(self.ticket, "implement", TASK + " now", ["a.py"], ["a.py"])

    def test_unauthorized_ticket(self):
        with self.assertRaisesRegex(ValueError, "no_session"):
            self.worker.work("0" * 32, "implement", TASK, ["a.py"], ["a.py"])
        self.assertEqual(self.api.script.requests, [])


if __name__ == "__main__":
    unittest.main()
