import json
import tempfile
import time
import unittest
from pathlib import Path
from zipfile import ZipFile

import build
from shadowgauge.contribution import contribute, pool
from shadowgauge.core import Store


class ContributionTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {
            "client": "codex",
            "unified": True,
            "since": 1,
            "b": {"url": "https://private-endpoint.invalid", "model": "private-route"},
        }
        self.store = Store(self.folder)

    def record(self, rid):
        self.store.reserve(
            {
                "id": rid,
                "ts": time.time(),
                "payload": {"task": "private prompt"},
                "mode": "native",
                "kind": "fix",
                "stage": "verified",
                "handoff": "review",
                "review_ts": time.time(),
                "cli_pair": True,
                "opportunity": "private-session",
                "alignment": "matched",
                "selected": "b",
                "quality": "equal",
                "acceptable": "both",
                "started": True,
                "judge_model": "private-parent",
                "judge_model_source": "response",
                "a": {
                    "status": "ok",
                    "context": "shared_only",
                    "model": "private-worker",
                    "host_total_tokens": 40,
                },
                "b": {"status": "ok", "model": "private-candidate", "input": 10, "output": 20},
                "reason": "private-text",
            },
            0,
        )

    def test_revisions_replace_old_counts_and_keep_corrections(self):
        self.record("private-id")
        old = contribute(self.folder, self.cfg)
        self.assertNotIn("private", old.read_text("utf8"))
        before = pool([old])[0]["counts"]
        self.assertEqual(before["verified_b"], 1)
        self.assertEqual(before["quality_equal"], 1)
        self.assertEqual(before["choice_b"], 1)
        self.assertEqual(before["acceptable_both"], 1)
        self.assertEqual(before["host_total_a"], 40)
        self.assertEqual(before["host_total_b"], 30)
        with self.store.edit("private-id") as row:
            row["stage"] = "selected"
            row["readback"] = "text_mismatch"
        self.record("private-id-2")
        new = contribute(self.folder, self.cfg)
        self.assertEqual(pool([new, old, new]), pool([old, new]))
        counts = pool([old, new])[0]["counts"]
        self.assertEqual((counts["series"], counts["reviews"], counts["verified_b"]), (1, 2, 1))
        self.assertEqual(counts["distinct_reviews"], 2)

    def test_separate_routes_clients_and_untrusted_inputs(self):
        self.record("private-id")
        path = contribute(self.folder, self.cfg)
        item = json.loads(path.read_text("utf8"))
        other = self.folder / "other.json"
        for change in ({"client": "claude"}, {"route": "c" * 32}, {}):
            other.write_text(json.dumps(dict(item, series="a" * 32, **change)), "utf8")
            groups = pool([path, other])
            self.assertEqual(len(groups), 2 if change else 1)
            self.assertEqual(sum(g["counts"]["reviews"] for g in groups), 2)
        for change in ({"reviews": True}, {"reviews": -1}, {"reviews": 3}, {"free_text": 1}):
            other.write_text(json.dumps(dict(item, counts={**item["counts"], **change})), "utf8")
            with self.assertRaises(ValueError):
                pool([path, other])

    def test_portable_archive_contains_only_application_and_guides(self):
        path = self.folder / "trial.zip"
        build.bundle(path)
        with ZipFile(path) as z:
            self.assertEqual(
                set(z.namelist()), {"quickstart.md", "quickstart.zh-CN.md", "ShadowGauge.pyz"}
            )
            with ZipFile(z.open("ShadowGauge.pyz")) as program:
                self.assertIn("__main__.py", program.namelist())
                self.assertIn("shadowgauge/contribution.py", program.namelist())
                self.assertFalse(any(".shadowgauge/" in name for name in program.namelist()))
        with self.assertRaises(FileExistsError):
            build.bundle(path)
