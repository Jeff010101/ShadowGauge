import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge.core import Store
from shadowgauge.handoff import _abandon, _missed, get, save


class ParentRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        with self.store.db() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM shadows")]

    def unit(self, rid, turn, **extra):
        save(
            self.store,
            rid,
            "s",
            turn,
            {"source": "parent", "task": "secret task", "base": {"a.py": "x"}, **extra},
        )

    def test_abandoned_old_turn_once(self):
        self.unit("old", "t1")
        self.unit("ran", "t1", a={"files": {}})
        self.unit("now", "t2")
        _abandon(self.store, "s", "t2")
        _abandon(self.store, "s", "t2")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["id"], rows[0]["reason"], rows[0]["opportunity"]),
            ("old", "abandoned_turn", "t1"),
        )
        self.assertNotIn("secret", json.dumps(rows))
        self.assertTrue(get(self.store, "old")["settled"])
        self.assertNotIn("settled", get(self.store, "now"))

    def test_launch_failed_not_double_counted(self):
        self.unit("u", "t1")
        _missed(self.store, "u", "t1", "launch_failed")
        _missed(self.store, "u", "t1", "abandoned_turn")
        rows = self.rows()
        self.assertEqual([r["reason"] for r in rows], ["launch_failed"])
        self.assertFalse(rows[0]["reserved"])


if __name__ == "__main__":
    unittest.main()
