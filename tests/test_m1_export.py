import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from shadowgauge.contribution import contribute, pool


def reviewed(started, **extra):
    return {
        "started": started,
        "ended": started + 1,
        "actor": "parent",
        "status": "reviewed",
        "goals": ["g"],
        "actual": "x",
        "alternative": "y",
        "route": "background",
        "native_model": "private-model",
        "reviews": [
            {
                "status": "paired",
                "verdict": "b",
                "accepted": {"a": False, "b": True},
                "judge": {"model": "private-judge"},
            }
        ],
        **extra,
    }


class M1ExportTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {
            "client": "codex",
            "unified": True,
            "since": 1,
            "b": {"url": "https://private.invalid", "model": "private-route"},
        }
        rows = [
            ("s1", "old", reviewed(0.5)),
            ("s1", "r1", reviewed(2, request_ref="ref")),
            ("s1", "r2", {"started": 4, "ended": 5, "actor": "parent", "status": "zzz private"}),
            # Would be linked as a revision if sessions were mixed.
            ("s2", "r3", reviewed(3.5, request_ref="new", revises="ref", revision_evidence="e")),
        ]
        with closing(sqlite3.connect(self.folder / "outcomes.sqlite")) as db, db:
            db.execute("CREATE TABLE outcomes(session TEXT, id TEXT, row TEXT)")
            db.executemany(
                "INSERT INTO outcomes VALUES (?,?,?)", [(s, i, json.dumps(r)) for s, i, r in rows]
            )

    def test_zero_delegate_outcomes_and_legacy_pooling(self):
        path = contribute(self.folder, self.cfg)
        self.assertNotIn("private", path.read_text("utf8"))
        item = json.loads(path.read_text("utf8"))
        self.assertEqual(item["version"], 3)
        self.assertNotIn("actions", item)
        counts = pool([path])[0]["counts"]
        self.assertEqual(counts["outcome_all_total"], 3)
        self.assertEqual(counts["outcome_all_paired"], 2)
        self.assertEqual(counts["outcome_parent_paired_background"], 2)
        self.assertEqual(counts["outcome_vote_b"], 2)
        self.assertEqual(counts["outcome_accepted_b"], 2)
        self.assertEqual(counts["outcome_gap_other"], 1)
        self.assertEqual(counts["outcome_series"], 1)

        legacy = self.folder / "legacy.json"
        old = {k: v for k, v in item.items() if k != "outcomes"}
        legacy.write_text(json.dumps(dict(old, version=1, series="a" * 32)), "utf8")
        counts = pool([path, legacy])[0]["counts"]
        self.assertEqual((counts["series"], counts["outcome_series"]), (2, 1))
        self.assertEqual(counts["action_series"], 0)

        for bad in ({"outcome_free_text": 1}, {"outcome_vote_b": -1}, {"outcome_all_total": 50}):
            legacy.write_text(
                json.dumps(dict(item, series="a" * 32, outcomes={**item["outcomes"], **bad})),
                "utf8",
            )
            with self.assertRaises(ValueError):
                pool([path, legacy])
        legacy.write_text(json.dumps(dict(item, version=1, series="a" * 32)), "utf8")
        with self.assertRaises(ValueError):
            pool([path, legacy])
