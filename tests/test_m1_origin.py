import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from shadowgauge import outcome_watch as ow
from shadowgauge.outcomes import Work, census


class ExposureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def db(self, units, votes=()):
        db = sqlite3.connect(self.dir / "metrics.sqlite")
        db.execute("CREATE TABLE units(id TEXT, session TEXT, ts REAL, data TEXT)")
        db.execute("CREATE TABLE shadows(id TEXT, data TEXT)")
        for key, item in units:
            db.execute("INSERT INTO units VALUES (?,?,?,?)", (key, "tok", 150.0, json.dumps(item)))
        for key, proof in votes:
            db.execute("INSERT INTO shadows VALUES (?,?)", (key, json.dumps(proof)))
        db.commit()
        db.close()

    def work(self, **kw):
        w = Work("k", "task", 100.0, ended=200.0)
        for k, v in kw.items():
            setattr(w, k, v)
        return w

    def test_review_with_multiple_delegates_blocks_background(self):
        self.db(
            [
                (
                    "u1",
                    {"source": "delegate", "child": "c1", "handoff": "review", "order": ["b", "a"]},
                ),
                ("u2", {"source": "delegate", "child": "c2"}),
            ]
        )
        w = self.work(delegates={"c1", "c2"})
        self.assertIsNone(ow.delegated(self.dir, "tok", "", w, {}))
        self.assertTrue(w.adopted)
        self.assertEqual(ow.delivery({"root": str(self.dir)}, w, {})[0], "existing_pair")

    def test_vote_without_receipt_and_unrelated_work(self):
        self.db(
            [("u1", {"source": "delegate", "child": "c1", "handoff": "native"})],
            [("u1", {"parent_vote": "a"})],
        )
        w = self.work(delegates={"c1"})
        ow.delegated(self.dir, "tok", "", w, {})
        self.assertTrue(w.adopted)
        other = self.work(delegates={"c9"})
        self.assertIsNone(ow.delegated(self.dir, "tok", "", other, {}))
        self.assertFalse(other.adopted)

    def test_intermediate_receipt_is_kept(self):
        sid = "21003234-8d30-4bb8-bcc8-c56c86fb2646"
        root = self.dir / "project"
        root.mkdir()
        events = self.dir / sid / "events.jsonl"
        events.parent.mkdir()
        rows = [
            ("session.start", {"sessionId": sid, "context": {"cwd": str(root)}}),
            ("user.message", {"delivery": "idle", "content": "Fix a.py"}),
            (
                "assistant.message",
                {"content": "ok\n\n[sg-0123456789abcdef]: #X", "toolRequests": [{"name": "edit"}]},
            ),
            ("assistant.message", {"content": "done"}),
            ("session.idle", {}),
        ]
        with events.open("w", encoding="utf8") as out:
            for i, (kind, data) in enumerate(rows, 1):
                out.write(
                    json.dumps(
                        {
                            "type": kind,
                            "data": data,
                            "id": str(i),
                            "timestamp": f"2025-01-01T00:00:{i:02d}Z",
                        }
                    )
                    + "\n"
                )
        [unit] = census(events, sid, root)
        self.assertEqual(unit.receipts, {"0123456789abcdef"})
        self.assertTrue(unit.adopted)
        self.assertEqual(unit.answer, "done")


if __name__ == "__main__":
    unittest.main()
