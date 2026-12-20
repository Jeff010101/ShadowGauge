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
    def test_check_groups_show_only_observed_outcomes_even_without_usage(self):
        block = {"mode": "compare", "policy": "p", "block": 1, "block_size": 2}
        rows = [dict(block, arm="native"), dict(block, arm="hybrid", independent="fail")]
        page, saved = build(rows)
        self.assertIn("At least one failed", page)
        self.assertNotIn("All passed", page)
        self.assertNotIn("Incomplete checks, no known failure", page)
        self.assertEqual(
            saved["comparisons"][0]["blocks"]["by_check"]["any_fail"]["combined_tokens"]["missing"],
            1,
        )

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
        self.assertIn("3 sessions in total", html)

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

    def test_host_meter_excludes_pending_and_unmeasured(self):
        _, data = build(
            [
                {"arm": "hybrid", "complete": True, "copilot_nano_aiu": 100, "calls": 12},
                {"arm": "hybrid", "complete": True},
                {"arm": "native", "complete": False, "copilot_nano_aiu": 500},
            ]
        )
        total = data["aggregates"]["total"]
        self.assertEqual(total["p50_copilot_nano_aiu"], 100)
        self.assertEqual(total["copilot_nano_aiu_samples"], 1)

    def test_background_does_not_add_completed_wall_time(self):
        html, data = build(
            [
                {
                    "state": "background",
                    "subagents": 1,
                    "subagent_turns": 5,
                    "linked_worktree_writes": 4,
                }
            ]
        )
        self.assertIn("Processing in background", html)
        total = data["aggregates"]["total"]
        self.assertEqual(
            (total["completed"], total["subagents"], total["linked_worktree_writes"]), (0, 1, 4)
        )
        self.assertIsNone(total["p50_wall_s"])

    def test_completed_subagent_totals_are_never_added_to_parent(self):
        _, data = build(
            [
                {
                    "subagents": 2,
                    "subagent_completions": 2,
                    "subagent_usage": [
                        {"durationMs": 128, "totalTokens": 2000},
                        {"durationMs": 256},
                    ],
                    "copilot_usage": {"inputTokens": 111, "outputTokens": 17},
                    "complete": True,
                    "wall_s": 5,
                }
            ]
        )
        total = data["aggregates"]["total"]
        self.assertEqual((total["p50_subagent_tokens"], total["p50_subagent_ms"]), (2000, 192))
        self.assertEqual(total["subagent_token_coverage"], "1/2")
        self.assertEqual((total["p50_copilot_input"], total["p50_copilot_output"]), (111, 17))
        self.assertEqual(total["p50_wall_s"], 5)
        self.assertIsNone(total["api_input"])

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

    def test_distinguishes_call_failures_from_inflight_and_local_limits(self):
        row = {
            "session": "1" * 64,
            "requested": "router/software",
            "history_queries": 2,
            "history_result_tokens": 70,
            "shell_calls": 1,
            "shell_result_tokens": None,
            "calls": [
                {"kind": "research", "status": s, "started": 1700000000}
                for s in ("http_429", "http_504", "started", "deadline", "missing_header", "advice")
            ],
        }
        html, data = build([row])
        self.assertEqual(
            [c["group"] for c in data["incidents"]],
            ["rate_limit", "upstream", "unknown", "local", "response"],
        )
        self.assertIn("Rate limited", html)
        self.assertIn("router/software", html)
        self.assertIn("2023-11-", html)
        total = data["aggregates"]["total"]
        self.assertEqual(total["candidate_failures"], 4)
        self.assertEqual(total["p50_history_tokens"], 70)
        self.assertIsNone(total["p50_shell_tokens"])
        self.assertIsNone(total["p50_read_tokens"])
        self.assertIsNone(total["api_input"])

    def test_independent_check_breakdown_per_policy_arm(self):
        base = {"mode": "compare", "policy": "p<1>"}
        rows = [
            dict(base, session="1", arm="native", independent="pass"),
            dict(base, session="2", arm="native", independent="fail"),
            dict(base, session="3", arm="native"),
            dict(base, session="4", arm="native", generated="pass"),
            dict(base, session="5", arm="hybrid", independent="pass", verified=True),
        ]
        html, data = build(rows)
        self.assertIn("1/4 passed, 1 failed, 2 missing", html)
        self.assertIn("1/1 passed, 0 failed, 0 missing", html)
        self.assertNotIn("p<1>", html)
        self.assertIn("p&lt;1&gt;", html)
        self.assertEqual(data["comparisons"][0]["native"]["independent"]["unknown"], 2)

    def test_windowed_block_summary_uses_original_assignment(self):
        usage = {"inputTokens": 10, "outputTokens": 2}
        base = {
            "mode": "compare",
            "policy": "p",
            "block_size": 2,
            "block": 1,
            "parent_usage": usage,
            "copilot_usage": usage,
        }
        rows = [
            dict(base, arm="native"),
            dict(base, arm="hybrid", policy="mixed-p", assigned_policy="p"),
            dict(base, arm="native", block=2),
        ]
        html, data = build(rows)
        self.assertIn("1 complete and 1 incomplete randomized blocks", html)
        self.assertIn("Hybrid lower", html)
        self.assertIn("Missing in Native only", html)
        self.assertIn("Missing in Hybrid only", html)
        self.assertIn("Missing in both", html)
        self.assertIn("failed sessions", html)
        item = data["comparisons"][0]
        self.assertEqual(item["blocks"]["combined_tokens"]["zero"], 1)
        self.assertEqual(item["hybrid"]["changed_policy"], 1)
        self.assertEqual({r["policy"] for r in data["aggregates"]["by_arm"]}, {"p"})

    def test_independent_check_breakdown_empty_arm(self):
        rows = [{"mode": "compare", "policy": "p", "arm": "hybrid", "session": "1"}]
        html, _ = build(rows)
        self.assertIn("0/0 passed, 0 failed, 0 missing", html)
        self.assertIn("0/1 passed, 0 failed, 1 missing", html)


if __name__ == "__main__":
    unittest.main()
