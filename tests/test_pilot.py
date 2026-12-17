import subprocess
import tempfile
import unittest
from pathlib import Path

from shadowgauge.demo import config, fixture
from shadowgauge.integrations import install, profile, session_start

PROMPT = "Fix negative clamp in app.py"
SOURCE = "def clamp(n):\n    return n\n"


class PilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "app"
        self.root.mkdir()
        self.folder = profile(self.base, self.root, "vscode")
        self.entry = Path(__file__).resolve().parents[1] / "sg.py"
        (self.root / "app.py").write_text(SOURCE)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True, stderr=subprocess.DEVNULL)
        self.event = {
            "source": "new",
            "sessionId": "pilot",
            "initialPrompt": PROMPT,
            "cwd": str(self.root),
        }
        self.api.script.requests.clear()
        self.api.script.responses = {
            "ok": {
                "summary": "adds clamp",
                "edits": [
                    {
                        "path": "app.py",
                        "before": "return n",
                        "after": "return max(n, 0)",
                    }
                ],
            }
        }

    def setup_hook(self, **updates):
        cfg = config(self.root, self.api)
        cfg.update(
            client="vscode",
            pilot="hybrid",
            strategy="execute",
            allow=["*.py"],
            limit=2,
            all_tasks=True,
        )
        cfg.update(updates)
        if cfg.get("all_tasks"):
            cfg["allow"] = ["*"]
        install(self.folder, self.entry, cfg, hook=True)

    def assert_untouched(self):
        self.assertEqual((self.root / "app.py").read_text(), SOURCE)

    def assert_no_leak(self):
        db = self.folder / "pilot.sqlite"
        if db.exists():
            data = db.read_bytes()
            for part in (PROMPT, "return n", "max(n, 0)", "adds clamp"):
                self.assertNotIn(part.encode(), data)

    def test_hybrid_proposes_without_writing(self):
        self.setup_hook()
        result = session_start(self.folder, self.event)
        self.assertIn("return max(n, 0)", result["additionalContext"])
        self.assert_untouched()
        self.assertEqual(len(self.api.script.requests), 1)
        self.assert_no_leak()

    def test_duplicate_and_resume_no_request(self):
        self.setup_hook()
        self.assertTrue(session_start(self.folder, self.event))
        self.api.script.requests.clear()
        self.assertFalse(session_start(self.folder, self.event))
        self.assertFalse(
            session_start(self.folder, dict(self.event, source="resume", sessionId="again"))
        )
        self.assertEqual(self.api.script.requests, [])
        self.assert_untouched()
        self.assert_no_leak()

    def test_optout_and_paused(self):
        self.setup_hook()
        self.assertEqual(
            session_start(self.folder, dict(self.event, initialPrompt=PROMPT + ", do not send")),
            {},
        )
        (self.folder / "paused").touch()
        self.assertEqual(session_start(self.folder, dict(self.event, sessionId="paused")), {})
        self.assertEqual(self.api.script.requests, [])
        self.assert_untouched()
        self.assert_no_leak()

    def test_compare(self):
        self.setup_hook(pilot="compare", limit=0)
        for n in range(4):
            session_start(self.folder, dict(self.event, sessionId=str(n)))
        self.assertEqual(len(self.api.script.requests), 2)
        self.assert_untouched()
        self.assert_no_leak()

    def test_native(self):
        self.setup_hook(pilot="native")
        self.assertFalse(session_start(self.folder, self.event))
        self.assertEqual(self.api.script.requests, [])

    def test_observe(self):
        self.setup_hook(pilot="observe")
        self.assertFalse(session_start(self.folder, self.event))
        self.assertEqual(self.api.script.requests, [])
