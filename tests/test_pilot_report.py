import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge.pilot_report import make_report


def build(rows):
    with tempfile.TemporaryDirectory() as tmp:
        page = make_report(rows, Path(tmp) / "out")
        html = page.read_text(encoding="utf-8")
        data = json.loads((page.parent / "pilot.json").read_text(encoding="utf-8"))
    return html, data


class PilotReportTest(unittest.TestCase):
    def test_html_escaped_and_offline(self):
        html, _ = build([{"session": "s1", "category": "<script>alert(1)</script>"}])
        self.assertNotIn("<script", html)
        self.assertIn("&lt;script&gt;", html)
        for bad in ("http://", "https://", "src=", "href="):
            self.assertNotIn(bad, html)

    def test_short_session_id(self):
        html, _ = build([{"session": "abcdefghijklmnopqrstuvwxyz"}])
        self.assertIn("abcdefghijkl", html)
        self.assertNotIn("abcdefghijklm", html)

    def test_missing_sessions_not_dropped(self):
        rows = [
            {"session": "a"},
            {"session": "b", "messages": 0},
            {"session": "c", "messages": 5},
        ]
        html, data = build(rows + ["junk"])
        total = data["aggregates"]["total"]
        self.assertEqual(total["sessions"], 3)
        self.assertEqual(total["trace_missing"], 2)
        self.assertEqual(len(data["rows"]), 3)
        self.assertIn("共 3 个会话", html)

    def test_candidates_vs_copilot_usage(self):
        row = {
            "session": "s",
            "copilot_usage": {"inputTokens": 100, "outputTokens": 50},
            "calls": [{"input": 7, "output": 3, "edits": [{"f": 1}], "verified": True}],
        }
        total = build([row])[1]["aggregates"]["total"]
        self.assertEqual((total["api_input"], total["api_output"]), (7, 3))
        self.assertEqual((total["p50_copilot_input"], total["p50_copilot_output"]), (100, 50))
        self.assertEqual((total["candidates"], total["verified_patches"]), (1, 1))
        self.assertEqual((total["api_coverage"], total["copilot_coverage"]), ("1/1", "1/1"))

    def test_separate_arm_and_category_aggregation(self):
        base = {"mode": "compare", "policy": "p"}
        rows = [
            dict(base, session="1", arm="native", category="bug"),
            dict(base, session="2", arm="native", category="doc"),
            dict(base, session="3", arm="hybrid", category="bug"),
        ]
        aggs = build(rows)[1]["aggregates"]
        by_arm = {a["arm"]: a for a in aggs["by_arm"]}
        self.assertEqual(len(aggs["by_arm"]), 2)
        self.assertEqual(by_arm["native"]["sessions"], 2)
        self.assertEqual(len(aggs["by_category"]), 3)
        self.assertEqual({a["category"] for a in aggs["by_category"]}, {"bug", "doc"})


if __name__ == "__main__":
    unittest.main()
