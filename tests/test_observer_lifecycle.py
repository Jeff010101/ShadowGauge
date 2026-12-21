import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from shadowgauge import outcome_watch as ow
from shadowgauge.core import digest
from shadowgauge.outcome_lock import owner
from shadowgauge.outcomes import Work

SID = "21003234-8d30-4bb8-bcc8-c56c86fb2646"


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "project"
        self.root.mkdir()
        self.folder = self.dir / "profile"
        self.folder.mkdir()
        events = self.dir / ".copilot/session-state" / SID / "events.jsonl"
        events.parent.mkdir(parents=True)
        events.write_text("", encoding="utf8")
        self.unit = Work("k1", "fix a.py", 100.0)
        self.unit.ended = 101.0
        self.unit.answer = "done"

    def seed(self, status):
        db = sqlite3.connect(self.folder / "outcomes.sqlite")
        db.execute(
            "CREATE TABLE IF NOT EXISTS outcomes(session TEXT, id TEXT, row TEXT, PRIMARY KEY(session,id))"
        )
        row = dict(ow.record(self.unit), status=status)
        with db:
            db.execute(
                "INSERT OR REPLACE INTO outcomes VALUES (?,?,?)",
                (digest(SID), digest(self.unit.key), json.dumps(row)),
            )
        db.close()

    def rows(self):
        db = sqlite3.connect(self.folder / "outcomes.sqlite")
        try:
            return db.execute("SELECT session,id,row FROM outcomes").fetchall()
        finally:
            db.close()

    def watch(self, send):
        args = SimpleNamespace(
            session=SID, watch=True, send=send, since=None, checkout=self.root, scope=None
        )

        def stop(_):
            raise KeyboardInterrupt

        with (
            mock.patch.object(Path, "home", return_value=self.dir),
            mock.patch.object(ow, "_profile", return_value={"root": str(self.root)}),
            mock.patch.object(ow, "census", return_value=[self.unit]),
            mock.patch.object(ow, "freeze", return_value={}),
            mock.patch.object(ow, "time", SimpleNamespace(time=lambda: 100, sleep=stop)),
            redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            ow.run(args, self.folder, self.root)

    def test_export_can_settle_a_closed_session_without_reopening_it(self):
        self.seed("reviewing")
        before = self.rows()
        with owner(self.folder, digest(SID)) as held:
            self.assertTrue(held)
            ow.settle_abandoned(self.folder)
            self.assertEqual(self.rows(), before)
        ow.settle_abandoned(self.folder)
        self.assertEqual(json.loads(self.rows()[0][2])["status"], "interrupted")

    def test_only_the_lock_owner_settles_an_abandoned_row(self):
        for status in ("planned", "reviewing"):
            with self.subTest(status=status):
                self.seed(status)
                before = self.rows()
                with (
                    mock.patch.object(ow, "structured") as planner,
                    mock.patch.object(ow, "agent") as candidate,
                    mock.patch.object(ow, "assess") as judge,
                ):
                    self.watch(send=False)
                    self.assertEqual(self.rows(), before)
                    with owner(self.folder, digest(SID)) as held:
                        self.assertTrue(held)
                        self.watch(send=True)
                        self.watch(send=True)
                        self.assertEqual(self.rows(), before)
                    self.watch(send=True)
                    [(_, _, raw)] = self.rows()
                    self.assertEqual(json.loads(raw)["status"], "interrupted")
                    settled = self.rows()
                    self.watch(send=False)
                    self.watch(send=True)
                    self.assertEqual(self.rows(), settled)
                    planner.assert_not_called()
                    candidate.assert_not_called()
                    judge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
