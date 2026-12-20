import math
import unittest

from shadowgauge.pilot_metrics import comparisons, session_values


class PilotMetricsTest(unittest.TestCase):
    def test_assignment_difference_counts_client_and_external_once(self):
        native = {"inputTokens": 100, "outputTokens": 20}
        client = {"inputTokens": 60, "outputTokens": 15}
        parent = {"inputTokens": 40, "outputTokens": 10}
        calls = [
            {"status": "advice", "input": 8, "output": 2},
            {"status": "deadline", "input": 4, "output": 1},
        ]
        base = {"policy": "same", "mode": "compare", "state": "complete", "complete": True}
        rows = [
            dict(base, arm="native", copilot_usage=native, parent_usage=native, calls=[]),
            dict(base, arm="hybrid", copilot_usage=client, parent_usage=parent, calls=calls),
        ]
        item = comparisons(rows)[0]
        delta = item["difference"]
        self.assertEqual(delta["parent_tokens"], 70)
        self.assertEqual(delta["client_tokens"], 45)
        self.assertEqual(delta["candidate_tokens"], -15)
        self.assertEqual(delta["combined_tokens"], 30)
        self.assertEqual(delta["failed_candidate_tokens"], -5)
        self.assertIsNone(delta["candidate_usd"])
        rows[1].update(state="background", complete=False)
        self.assertIsNone(comparisons(rows)[0]["difference"]["combined_tokens"])

    def test_interrupted_and_unknown_policy(self):
        self.assertIsNone(
            session_values({"complete": False, "submit_to_done_s": 5})["submit_to_done_s"]
        )
        rows = [
            {"mode": "compare", "arm": "native", "parent_failed_checks": 1},
            {"mode": "compare", "arm": "hybrid", "parent_failed_checks": 1, "independent": "fail"},
        ]
        (item,) = comparisons(rows)
        self.assertEqual(item["policy"], "unknown")
        self.assertEqual(item["native"]["completed"], 0)
        self.assertEqual(item["native"]["independent"], {"pass": 0, "fail": 0, "unknown": 1})
        self.assertEqual(item["hybrid"]["mean"]["parent_failed_checks"], 1)
        self.assertTrue(all(v is None for v in item["difference"].values()))

    def test_stale_host_summary_and_partial_fields(self):
        stale = session_values({"copilot_usage": {"inputTokens": 100, "outputTokens": 50}})
        self.assertIsNone(stale["client_tokens"])
        self.assertIsNone(stale["combined_tokens"])
        part = session_values({"parent_usage": None, "copilot_usage": {"inputTokens": 100}})
        self.assertIsNone(part["parent_input"])
        self.assertEqual(part["client_input"], 100)
        self.assertIsNone(part["client_output"])
        self.assertIsNone(part["client_tokens"])
        self.assertEqual((part["candidate_tokens"], part["combined_input"]), (0, 100))

    def test_checkpoint_is_not_final_usage(self):
        row = {
            "state": "interrupted",
            "complete": False,
            "usage_source": "checkpoint",
            "copilot_nano_aiu": 100,
        }
        self.assertIsNone(session_values(row)["copilot_nano_aiu"])
        row.update(usage_source="shutdown")
        self.assertEqual(session_values(row)["copilot_nano_aiu"], 100)

    def test_unchanged_assignment_is_not_a_policy_change(self):
        rows = [{"mode": "compare", "arm": "native", "assigned_policy": "p", "policy": "p"}]
        self.assertEqual(comparisons(rows)[0]["native"]["changed_policy"], 0)

    def test_multiple_failed_calls(self):
        calls = [
            {"dispatched": False, "input": 9},
            {"status": "http_429"},
            {"status": "deadline", "input": 0, "output": 0},
        ]
        self.assertIsNone(session_values({"calls": calls})["candidate_input"])
        undispatched = {"calls": [{"dispatched": False}, {"dispatched": False}]}
        self.assertEqual(session_values(undispatched)["candidate_tokens"], 0)
        rows = [dict(undispatched, mode="compare", arm="hybrid", policy="p")]
        self.assertEqual(comparisons(rows)[0]["hybrid"]["no_dispatch"], 1)

    def test_cost_accepts_floats_tokens_do_not(self):
        v = session_values(
            {
                "copilot_nano_aiu": 2.5,
                "usage_source": "shutdown",
                "calls": [
                    {"input": 10, "output": 5, "estimated_usd": 0.25},
                    {"input": 1, "output": 1, "estimated_usd": 0.5},
                ],
            }
        )
        self.assertEqual((v["candidate_tokens"], v["candidate_usd"]), (17, 0.75))
        self.assertEqual(v["copilot_nano_aiu"], 2.5)
        bad = session_values({"calls": [{"input": 10.0, "output": 5, "estimated_usd": math.nan}]})
        self.assertIsNone(bad["candidate_input"])
        self.assertIsNone(bad["candidate_usd"])

    def test_mixed_policies_and_models(self):
        base = {"mode": "compare", "parent_repairs": 2}
        rows = [
            dict(base, arm="native", policy="p", model="model-a", parent_failed_checks=1),
            dict(
                base,
                arm="native",
                policy="mixed-p",
                assigned_policy="p",
                model="model-b",
                parent_failed_checks=3,
            ),
            dict(base, arm="hybrid", policy="p", model="model-a", parent_repairs=1),
            dict(base, mode="solo", arm="native", policy="p"),
        ]
        (item,) = comparisons(rows)
        native, hybrid = item["native"], item["hybrid"]
        self.assertEqual(
            (item["policy"], native["sessions"], native["changed_policy"]), ("p", 2, 1)
        )
        self.assertEqual(native["models"], {"model-a": 1, "model-b": 1})
        self.assertEqual(native["mean"]["parent_failed_checks"], 2)
        self.assertEqual(hybrid["known"]["parent_failed_checks"], 0)
        self.assertIsNone(item["difference"]["parent_failed_checks"])
        self.assertEqual(item["difference"]["parent_repairs"], 1)

    def test_failed_candidate_tokens(self):
        def failed(calls):
            return session_values({"calls": calls})["failed_candidate_tokens"]

        ok = [
            {"status": "advice", "input": 100, "output": 100},
            {"status": "proposed", "input": 50, "output": 50},
        ]
        self.assertEqual(failed(ok), 0)
        self.assertEqual(failed([]), 0)
        self.assertEqual(session_values({})["failed_candidate_tokens"], 0)
        calls = ok + [
            {"status": "http_429", "input": 10, "output": 2},
            {"status": "deadline", "input": 0, "output": 0},
            {"status": "deadline", "input": 3, "output": 1},
            {"dispatched": False, "status": "http_500", "input": 99, "output": 99},
        ]
        self.assertEqual(failed(calls), 16)
        self.assertIsNone(failed(ok + [{"status": "started", "input": 1, "output": 1}]))
        self.assertIsNone(failed(ok + [{"input": 1, "output": 1}]))
        self.assertIsNone(failed([{"status": "http_429", "output": 1}]))
        self.assertIsNone(failed([{"status": "http_429", "input": 1}]))
        self.assertEqual(
            failed([{"dispatched": False, "status": "started", "input": 5, "output": 5}]), 0
        )
        usage = {"inputTokens": 7, "outputTokens": 3}
        v = session_values({"parent_usage": usage, "copilot_usage": usage, "calls": calls})
        self.assertEqual(v["candidate_tokens"], 316)
        self.assertEqual(v["combined_tokens"], 10 + 316)

    def test_failed_candidate_tokens_comparison(self):
        def row(arm, calls):
            return {"mode": "compare", "arm": arm, "policy": "p", "calls": calls}

        bad = [{"status": "http_429", "input": 4, "output": 2}]
        rows = [
            row("native", bad),
            row("native", []),
            row("hybrid", bad),
            row("hybrid", [{"status": "started"}]),
        ]
        (item,) = comparisons(rows)
        key = "failed_candidate_tokens"
        self.assertEqual(item["native"]["known"][key], 2)
        self.assertEqual(item["native"]["mean"][key], 3)
        self.assertEqual(item["hybrid"]["known"][key], 1)
        self.assertIsNone(item["hybrid"]["mean"][key])
        self.assertIsNone(item["difference"][key])
        rows[3] = row("hybrid", [{"status": "proposed", "input": 1, "output": 1}])
        (item,) = comparisons(rows)
        self.assertEqual(item["hybrid"]["mean"][key], 3)
        self.assertEqual(item["difference"][key], 0)


if __name__ == "__main__":
    unittest.main()
