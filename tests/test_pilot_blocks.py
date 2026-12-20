import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge import pilot_store

P50 = "adaptive-aaaaaaaaaa"
P75 = "adaptive-h75-bbbbbbbbbb"


class BlockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def add(self, name, started, arm, policy=P50, mode="compare"):
        with pilot_store.ledger(self.folder) as db:
            db.execute(
                "INSERT INTO sessions (session,started,mode,arm,policy,category,status)"
                " VALUES (?,?,?,?,?,'c','done')",
                (name, started, mode, arm, policy),
            )

    def by_session(self, since=0):
        return {r["session"]: r for r in pilot_store.rows(self.folder, since)}

    def test_pairs_follow_insertion_order(self):
        # started deliberately decreases so time order differs from insertion order
        for i, arm in enumerate(["native", "hybrid", "hybrid", "native", "native"]):
            self.add(f"s{i}", 100 - i, arm)
        got = self.by_session()
        self.assertEqual([got[f"s{i}"]["block"] for i in range(5)], [1, 1, 2, 2, 3])
        self.assertTrue(all(got[f"s{i}"]["block_size"] == 2 for i in range(5)))

    def test_h75_uses_blocks_of_four_and_policies_are_separate(self):
        for i in range(5):
            self.add(f"q{i}", i + 1, "hybrid" if i else "native", P75)
        self.add("p0", 10, "native", P50)
        got = self.by_session()
        self.assertEqual([got[f"q{i}"]["block"] for i in range(5)], [1, 1, 1, 1, 2])
        self.assertTrue(all(got[f"q{i}"]["block_size"] == 4 for i in range(5)))
        self.assertEqual((got["p0"]["block"], got["p0"]["block_size"]), (1, 2))

    def test_unassigned_and_non_compare_get_no_block_and_take_no_position(self):
        self.add("a", 1, "native")
        self.add("skip", 2, "unassigned")
        self.add("solo", 3, "hybrid", mode="hybrid")
        self.add("b", 4, "hybrid")
        self.add("c", 5, "native")
        got = self.by_session()
        for name in ("skip", "solo"):
            self.assertNotIn("block", got[name])
            self.assertNotIn("block_size", got[name])
        self.assertEqual([got[n]["block"] for n in ("a", "b", "c")], [1, 1, 2])

    def test_since_keeps_original_block(self):
        for i, arm in enumerate(["native", "hybrid", "hybrid", "native"]):
            self.add(f"s{i}", 10 * (i + 1), arm)
        got = self.by_session(since=20)
        self.assertEqual(set(got), {"s1", "s2", "s3"})
        self.assertEqual(
            [(got[n]["block"], got[n]["block_size"]) for n in ("s1", "s2", "s3")],
            [(1, 2), (2, 2), (2, 2)],
        )

    def test_real_assignments_stay_grouped_across_skips_and_policies(self):
        cfg = {
            "pilot": "compare",
            "strategy": "adaptive",
            "budget": 0,
            "defer_validation": True,
            "b": {"model": "worker", "url": "example", "timeout": 1},
        }
        for i in range(8):
            for pct in (50, 75):
                opts = dict(cfg, hybrid_percent=pct)
                pilot_store.assign(self.folder, opts, f"{pct}-skip-{i}", "other", "skip")
                pilot_store.assign(self.folder, opts, f"{pct}-{i}", "other", None)
        from shadowgauge.pilot_metrics import comparisons

        groups = comparisons(pilot_store.rows(self.folder))
        self.assertEqual(sorted(g["blocks"]["complete"] for g in groups), [2, 4])
        self.assertTrue(all(g["blocks"]["incomplete"] == 0 for g in groups))

    def test_window_uses_assignment_time_even_if_trace_crosses_boundary(self):
        self.add("old", 9, "hybrid")
        self.add("new", 11, "native")
        with pilot_store.ledger(self.folder) as db:
            for sid, started in (("old", 11), ("new", 9), ("unassigned", 12)):
                trace = json.dumps({"session": sid, "started": started, "complete": True})
                db.execute("INSERT INTO traces VALUES(?,?,?)", (sid, started, trace))
        got = self.by_session(since=10)
        self.assertEqual(set(got), {"new", "unassigned"})
        self.assertTrue(got["new"]["complete"])
        self.assertEqual(got["new"]["started"], 11)
        self.assertEqual(got["unassigned"]["status"], "no_hook")


if __name__ == "__main__":
    unittest.main()
