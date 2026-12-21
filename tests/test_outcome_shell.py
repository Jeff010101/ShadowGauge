import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from shadowgauge import outcome_watch as ow
from shadowgauge.outcomes import Work


class ShellTargetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / "src").mkdir()
        (self.dir / "src/a.py").write_text("old\n", encoding="utf8")
        (self.dir / "src/b.py").write_text("keep\n", encoding="utf8")
        (self.dir / "logo.png").write_bytes(b"\x89PNG\0\0binary")
        os.utime(self.dir / "logo.png", (time.time() - 100, time.time() - 100))
        self.cfg = {"root": str(self.dir), "allow": ["*"]}
        self.inventory = ow.freeze(self.cfg, None)

    def work(self):
        now = time.time()
        w = Work("k", "update src/a.py and add src/new.py", now - 5)
        w.ended, w.tools, w.answer = now + 5, {"bash"}, "done"
        return w

    def test_named_targets_only(self):
        (self.dir / "src/a.py").write_text("new\n", encoding="utf8")
        (self.dir / "src/new.py").write_text("x\n", encoding="utf8")
        gap, native = ow.delivery(self.cfg, self.work(), {}, self.inventory)
        self.assertEqual(gap, "")
        self.assertEqual(native["files"], {"src/a.py": "new\n", "src/new.py": "x\n"})
        (self.dir / "src/b.py").write_text("other\n", encoding="utf8")
        self.assertEqual(
            ow.delivery(self.cfg, self.work(), {}, self.inventory)[0], "unverified_tools"
        )

    def test_unnamed_new_or_deleted_path_rejected(self):
        (self.dir / "src/a.py").write_text("new\n", encoding="utf8")
        (self.dir / "src/stray.py").write_text("x\n", encoding="utf8")
        self.assertEqual(
            ow.delivery(self.cfg, self.work(), {}, self.inventory)[0], "unverified_tools"
        )
        (self.dir / "src/stray.py").unlink()
        (self.dir / "src/b.py").unlink()
        self.assertEqual(
            ow.delivery(self.cfg, self.work(), {}, self.inventory)[0], "unverified_tools"
        )

    def test_unrelated_binary_allowed_unless_modified(self):
        (self.dir / "src/a.py").write_text("new\n", encoding="utf8")
        gap, native = ow.delivery(self.cfg, self.work(), {}, self.inventory)
        self.assertEqual(gap, "")
        self.assertEqual(native["files"], {"src/a.py": "new\n"})
        (self.dir / "logo.png").write_bytes(b"\x89PNG\0\0changed")
        self.assertEqual(
            ow.delivery(self.cfg, self.work(), {}, self.inventory)[0], "unverified_tools"
        )

    def test_result_stays_artifact_only(self):
        from unittest import mock

        (self.dir / "src/a.py").write_text("new\n", encoding="utf8")
        reply = {"status": "ok", "content": {"files": {"src/a.py": "alt\n"}}}
        with (
            mock.patch.object(ow, "agent", return_value=reply),
            mock.patch.object(ow, "assess", return_value={"status": "paired"}),
        ):
            planned = ({"status": "planned"}, ["g"], {})
            row = ow.finish(self.cfg, self.work(), planned, None, lambda: True, self.inventory)
        self.assertEqual(row["status"], "reviewed")
        self.assertTrue(row["artifact_only"])


if __name__ == "__main__":
    unittest.main()
