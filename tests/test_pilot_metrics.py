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


def _brow(arm, block, size, combined, parent, policy="p"):
    return {
        "mode": "compare",
        "arm": arm,
        "policy": policy,
        "block": block,
        "block_size": size,
        "copilot_usage": {"inputTokens": combined, "outputTokens": 0},
        "parent_usage": {"inputTokens": parent, "outputTokens": 0},
        "calls": [],
    }


class PilotBlocksEvidenceTest(unittest.TestCase):
    def blocks(self, rows, policy="p"):
        return next(i for i in comparisons(rows) if i["policy"] == policy)["blocks"]

    def test_composition_describes_whole_blocks_without_changing_denominators(self):
        rows = [
            dict(
                _brow("hybrid" if j else "native", block, size, 7, 4),
                category="fix",
                actual_models=["m1"],
                model="ignored",
            )
            for block, size in enumerate((2, 4, 2, 4), 1)
            for j in range(size)
        ]
        rows[0]["actual_models"] = ["openai/M1"]
        rows[5]["category"] = "test"
        rows[6]["actual_models"] = ["m2"]
        rows[10].update(policy="mixed-p", assigned_policy="p")
        rows.append(_brow("native", 5, 2, 7, 4))
        (item,) = comparisons(rows)
        self.assertEqual(item["composition"], {"same": 1, "different": 2, "unknown": 1})
        self.assertEqual(item["blocks"]["combined_tokens"]["measured"], 4)
        self.assertEqual(item["blocks"]["incomplete"], 1)
        self.assertEqual(item["native"]["sessions"], 5)
        self.assertEqual(item["hybrid"]["sessions"], 8)

    def test_selected_model_cannot_substitute_for_observations(self):
        native = dict(_brow("native", 1, 2, 5, 4), model="m1", category="fix", actual_models=["m1"])
        for change in (
            {"actual_models": None},
            {"actual_models": ["m1", "m2"]},
            {"actual_models": ["auto"]},
            {"actual_models": ["router/model"]},
            {"model_changed": True},
            {"category": "unknown"},
            {"category": None},
        ):
            with self.subTest(change=change):
                (item,) = comparisons([native, dict(native, arm="hybrid", **change)])
                self.assertEqual(item["composition"], {"same": 0, "different": 0, "unknown": 1})

    def test_pair_and_quad_complete_with_signs(self):
        rows = [
            _brow("native", 1, 2, 100, 50),
            _brow("hybrid", 1, 2, 60, 60),
            _brow("native", 2, 4, 100, 10),
            _brow("hybrid", 2, 4, 100, 10),
            _brow("hybrid", 2, 4, 90, 10),
            _brow("hybrid", 2, 4, 110, 10),
            _brow("native", 3, 2, 10, 5),
            _brow("hybrid", 3, 2, 20, 5),
        ]
        b = self.blocks(rows)
        self.assertEqual((b["complete"], b["incomplete"]), (3, 0))
        self.assertEqual(
            b["combined_tokens"], {"measured": 3, "positive": 1, "zero": 1, "negative": 1}
        )
        self.assertEqual(
            b["parent_tokens"], {"measured": 3, "positive": 0, "zero": 2, "negative": 1}
        )

    def test_incomplete_blocks(self):
        rows = [
            _brow("native", 1, 2, 1, 1),  # missing hybrid
            _brow("native", 2, 4, 1, 1),  # wrong counts: 1 native + 2 hybrid
            _brow("hybrid", 2, 4, 1, 1),
            _brow("hybrid", 2, 4, 1, 1),
            _brow("native", 3, 2, 1, 1),  # inconsistent size
            _brow("hybrid", 3, 4, 1, 1),
            _brow("native", 4, 3, 1, 1),  # invalid size
            _brow("hybrid", 4, 3, 1, 1),
            _brow("hybrid", 4, 3, 1, 1),
            _brow("native", 5, None, 1, 1),  # missing size
            _brow("hybrid", 5, None, 1, 1),
            _brow("native", 6, True, 1, 1),  # bool size
            _brow("native", 7, 2, 1, 1),  # two natives, no hybrid
            _brow("native", 7, 2, 1, 1),
        ]
        b = self.blocks(rows)
        self.assertEqual((b["complete"], b["incomplete"]), (0, 7))
        for metric in ("combined_tokens", "parent_tokens"):
            self.assertEqual(b[metric], {"measured": 0, "positive": 0, "zero": 0, "negative": 0})

    def test_missing_block_ids_fabricate_nothing(self):
        zero = {"measured": 0, "positive": 0, "zero": 0, "negative": 0}
        ids = [None, True, 0, -1, "1", 1.0]
        rows = []
        for i, bid in enumerate(ids):
            rows.append(_brow("native", bid, 2, 10, 10))
            rows.append(_brow("hybrid", bid, 2, 5, 5))
        rows.append({"mode": "compare", "arm": "native", "policy": "p"})
        b = self.blocks(rows)
        self.assertEqual((b["complete"], b["incomplete"]), (0, 0))
        self.assertEqual(b["combined_tokens"], zero)
        self.assertEqual(b["parent_tokens"], zero)
        (item,) = comparisons(rows)
        self.assertEqual(item["native"]["sessions"], 7)
        self.assertEqual(item["hybrid"]["sessions"], 6)

    def test_missing_measurements_count_complete_blocks_once_per_metric(self):
        rows = [
            _brow("native", 1, 2, None, 0),
            _brow("hybrid", 1, 2, 7, 0),
            _brow("native", 2, 4, 5, 5),
            _brow("hybrid", 2, 4, 6, None),
            _brow("hybrid", 2, 4, None, 4),
            dict(_brow("hybrid", 2, 4, 4, 4), calls=[{"status": "http_503"}]),
            _brow("native", 3, 2, None, None),
            _brow("hybrid", 3, 2, None, 0),
            _brow("native", 4, 2, None, None),
        ]
        b = self.blocks(rows)
        self.assertEqual((b["complete"], b["incomplete"]), (3, 1))
        self.assertEqual(b["parent_tokens"]["zero"], 1)
        missing = b["missing_counts"]
        self.assertEqual(
            missing["combined_tokens"], {"native_only": 1, "hybrid_only": 1, "both": 1}
        )
        self.assertEqual(missing["parent_tokens"], {"native_only": 1, "hybrid_only": 1, "both": 0})
        for metric, counts in missing.items():
            self.assertEqual(b[metric]["measured"] + sum(counts.values()), b["complete"])

    def test_missing_metric_leaves_only_that_metric_unmeasured(self):
        rows = [
            _brow("native", 1, 2, 100, 50),
            _brow("hybrid", 1, 2, 60, None),
            _brow("native", 2, 2, 100, 50),
            _brow("hybrid", 2, 2, 60, 40),
        ]
        b = self.blocks(rows)
        self.assertEqual((b["complete"], b["incomplete"]), (2, 0))
        self.assertEqual(
            b["combined_tokens"], {"measured": 2, "positive": 2, "zero": 0, "negative": 0}
        )
        self.assertEqual(
            b["parent_tokens"], {"measured": 1, "positive": 1, "zero": 0, "negative": 0}
        )
        rows[0]["parent_usage"] = {"inputTokens": None, "outputTokens": 0}
        b = self.blocks(rows)
        self.assertEqual(b["parent_tokens"]["measured"], 1)
        self.assertEqual(b["combined_tokens"]["measured"], 2)

    def test_separate_policies_have_own_blocks(self):
        rows = [
            _brow("native", 1, 2, 10, 10, policy="a"),
            _brow("hybrid", 1, 2, 5, 5, policy="a"),
            _brow("native", 1, 2, 5, 5, policy="b"),
            _brow("native", 2, 2, 5, 5, policy="b"),
        ]
        a, b = self.blocks(rows, "a"), self.blocks(rows, "b")
        self.assertEqual((a["complete"], a["incomplete"]), (1, 0))
        self.assertEqual((b["complete"], b["incomplete"]), (0, 2))
        self.assertEqual(a["combined_tokens"]["positive"], 1)
        self.assertEqual(b["combined_tokens"]["measured"], 0)

    def test_independent_checks_split_usage_without_filtering_failures_or_unknowns(self):
        rows = [
            dict(_brow("native", 1, 2, 100, 70), independent="pass"),
            dict(_brow("hybrid", 1, 2, 120, 30), independent="pass"),
            dict(_brow("native", 2, 4, 60, 45), independent="pass"),
            dict(_brow("hybrid", 2, 4, 70, 40), independent="pass"),
            dict(_brow("hybrid", 2, 4, None, 45), independent="fail"),
            _brow("hybrid", 2, 4, 55, 50),
            dict(_brow("native", 3, 2, 80, 30), generated="pass"),
            dict(_brow("hybrid", 3, 2, 70, None), independent="pass"),
            dict(_brow("native", 4, 2, 99, 88), independent="fail"),
        ]
        blocks = self.blocks(rows)
        groups = blocks["by_check"]
        self.assertEqual(groups["all_pass"]["parent_tokens"]["positive"], 1)
        self.assertEqual(groups["all_pass"]["combined_tokens"]["negative"], 1)
        self.assertEqual(groups["any_fail"]["combined_tokens"]["missing"], 1)
        self.assertEqual(groups["any_fail"]["parent_tokens"]["zero"], 1)
        self.assertEqual(groups["unknown"]["combined_tokens"]["positive"], 1)
        self.assertEqual(groups["unknown"]["parent_tokens"]["missing"], 1)
        for metric in ("parent_tokens", "combined_tokens"):
            for key in ("positive", "zero", "negative"):
                self.assertEqual(sum(g[metric][key] for g in groups.values()), blocks[metric][key])
            self.assertEqual(sum(sum(g[metric].values()) for g in groups.values()), 3)

    def test_existing_means_and_differences_unchanged(self):
        rows = [
            _brow("native", 1, 2, 100, 50),
            _brow("hybrid", 1, 2, 60, 40),
            _brow("native", 2, 2, 80, 30),
        ]
        plain = [{k: v for k, v in r.items() if k not in ("block", "block_size")} for r in rows]
        (with_blocks,) = comparisons(rows)
        (without,) = comparisons(plain)
        for key in ("native", "hybrid", "difference"):
            self.assertEqual(with_blocks[key], without[key])
        self.assertEqual(with_blocks["native"]["sessions"], 2)
        self.assertEqual(with_blocks["native"]["mean"]["combined_tokens"], 90)
        self.assertEqual(with_blocks["difference"]["combined_tokens"], 30)
        self.assertEqual(without["blocks"]["complete"], 0)
        self.assertEqual(
            (with_blocks["blocks"]["complete"], with_blocks["blocks"]["incomplete"]), (1, 1)
        )


if __name__ == "__main__":
    unittest.main()
