"""Unit tests for paired evaluation statistics."""

import unittest
from copy import deepcopy

from shadowgauge.metrics import (
    exclusion,
    judge_group,
    measure,
    paired_latency,
    paired_summary,
    primary_comparison,
    usage_summary,
)


def sample():
    return {
        "mode": "native",
        "decision": "a",
        "selected": "a",
        "stage": "verified",
        "a": {"status": "ok", "context": "shared_only", "ms": 200},
        "b": {"status": "ok", "ms": 100},
        "score_eligible": True,
        "brief_sha256": "f" * 64,
        "alignment": "matched",
    }


class EvaluationTests(unittest.TestCase):
    def test_verified_but_incomparable_is_not_a_win(self):
        row = sample()
        row["alignment"] = "different"
        decided, scored, wins, adopted = measure([row])
        self.assertTrue(exclusion(row))
        self.assertEqual((decided, scored, wins["a"], adopted["a"]), (1, 0, 0, 1))

    def test_verified_tie_does_not_produce_a_winner(self):
        row = sample()
        row["decision"] = "tie"
        _, scored, wins, adopted = measure([row])
        self.assertEqual((scored, wins["tie"], wins["a"], adopted["a"]), (1, 1, 0, 1))

    def test_report_excludes_missing_durations_without_losing_a_row(self):
        from shadowgauge.report import section

        for arm in ({"status": "expired"}, {"status": "ok"}, {"status": "ok", "ms": None}):
            row = dict(sample(), a=arm, service="sample", kind="answer")
            result = section([row], "native")
            self.assertIn("Native post-submit wait P50</label><strong>—", result)
            self.assertIn("sample", result)
        timed = dict(row, a={"status": "ok", "ms": 1200})
        mixed = section([timed, row], "native")
        self.assertIn("1,200 ms", mixed)
        self.assertIn("Native subagent</td><td>0</td>", mixed)

    def test_latency_does_not_change_evaluation_statistics(self):
        valid = sample()
        excluded = sample()
        excluded["alignment"] = "different"
        rows = [valid, excluded]
        before = measure(rows)
        paired_latency(rows)
        self.assertEqual(measure(rows), before)
        decided, scored, wins, adopted = before
        self.assertEqual((decided, scored, wins["a"], adopted["a"]), (2, 1, 1, 2))


class PairedLatencyTests(unittest.TestCase):
    def row(self, a_ms, b_ms):
        row = sample()
        row["a"]["ms"] = a_ms
        row["b"]["ms"] = b_ms
        return row

    def assert_empty(self, rows):
        self.assertEqual(
            paired_latency(rows),
            {
                "count": 0,
                "a_faster": 0,
                "b_faster": 0,
                "ties": 0,
                "median_delta_ms": None,
            },
        )

    def test_empty_inputs(self):
        self.assert_empty([])
        self.assert_empty(iter(()))

    def test_single_pairs_and_zero_timings(self):
        for a_ms, b_ms, faster in (
            (0, 5, "a_faster"),
            (5, 0, "b_faster"),
            (0, 0, "ties"),
            (7, 7, "ties"),
        ):
            with self.subTest(a_ms=a_ms, b_ms=b_ms):
                expected = {
                    "count": 1,
                    "a_faster": 0,
                    "b_faster": 0,
                    "ties": 0,
                    "median_delta_ms": b_ms - a_ms,
                }
                expected[faster] = 1
                self.assertEqual(paired_latency([self.row(a_ms, b_ms)]), expected)

    def test_counts_and_odd_median(self):
        rows = [self.row(a, b) for a, b in ((0, 5), (8, 2), (4, 4), (1, 11), (9, 3))]
        self.assertEqual(
            paired_latency(rows),
            {
                "count": 5,
                "a_faster": 2,
                "b_faster": 2,
                "ties": 1,
                "median_delta_ms": 0,
            },
        )

    def test_median_is_of_paired_deltas_not_difference_of_medians(self):
        rows = [self.row(a, b) for a, b in ((0, 1), (100, 200), (101, 102))]
        result = paired_latency(rows)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["a_faster"], 3)
        self.assertEqual(result["median_delta_ms"], 1)

    def test_even_median_averages_middle_values(self):
        cases = (
            ([(0, 12), (9, 0), (0, 4), (3, 0)], 0.5),
            ([(9, 0), (2, 0)], -5.5),
            ([(0, 2), (0, 3)], 2.5),
        )
        for timings, expected in cases:
            with self.subTest(timings=timings):
                result = paired_latency([self.row(a, b) for a, b in timings])
                self.assertEqual(result["count"], len(timings))
                self.assertEqual(result["median_delta_ms"], expected)

    def test_invalid_timings_on_either_side_are_excluded(self):
        invalid_rows = []
        for side in ("a", "b"):
            for value in (-1, True, False, 0.0, 1.0, "1", None):
                with self.subTest(side=side, value=value):
                    row = sample()
                    row[side]["ms"] = value
                    self.assert_empty([row])
                    invalid_rows.append(row)
            row = sample()
            del row[side]["ms"]
            self.assert_empty([row])
            invalid_rows.append(row)
        self.assert_empty(invalid_rows)
        valid = self.row(0, 2)
        self.assertEqual(
            paired_latency(invalid_rows + [valid]),
            paired_latency([valid]),
        )

    def test_all_exclusion_conditions_are_respected(self):
        changes = (
            {"decision": None},
            {"a": {"status": "error", "ms": 200}},
            {"b": {"status": "error", "ms": 100}},
            {"a": {}},
            {"b": {}},
            {"score_eligible": False, "exclude_reason": "manual"},
            {"score_eligible": None},
            {"score_eligible": 1},
            {"brief_sha256": ""},
            {"alignment": "different"},
            {"a": {"status": "ok", "context": "extra", "ms": 200}},
            {"a": {"status": "ok", "context": "unknown", "ms": 200}},
            {"a": {"status": "ok", "ms": 200}},
        )
        excluded = []
        for change in changes:
            with self.subTest(change=change):
                row = sample()
                row.update(change)
                self.assertTrue(exclusion(row))
                self.assert_empty([row])
                excluded.append(row)
        for key in ("decision", "a", "b", "score_eligible", "brief_sha256", "alignment"):
            with self.subTest(missing=key):
                row = sample()
                del row[key]
                self.assertTrue(exclusion(row))
                self.assert_empty([row])
                excluded.append(row)
        self.assert_empty(excluded)
        valid = self.row(1, 4)
        self.assertEqual(paired_latency(excluded + [valid]), paired_latency([valid]))

    def test_non_native_context_uses_existing_exclusion_rules(self):
        row = sample()
        row["mode"] = "api"
        row["a"]["context"] = "extra"
        self.assertFalse(exclusion(row))
        self.assertEqual(paired_latency([row])["count"], 1)

    def test_latency_is_independent_of_decision_and_adoption(self):
        for decision in ("a", "b", "tie"):
            with self.subTest(decision=decision):
                row = sample()
                row["decision"] = decision
                row["selected"] = "b"
                row["stage"] = "reviewed"
                self.assertEqual(
                    paired_latency([row]),
                    {
                        "count": 1,
                        "a_faster": 0,
                        "b_faster": 1,
                        "ties": 0,
                        "median_delta_ms": -100,
                    },
                )

    def test_generator_and_single_traversal_input(self):
        rows = [self.row(10, 1), self.row(0, 4), self.row(3, 3)]
        expected = paired_latency(rows)
        self.assertEqual(paired_latency(row for row in rows), expected)

        class SingleTraversal:
            def __init__(self, values):
                self.values = values
                self.iterated = False

            def __iter__(self):
                if self.iterated:
                    raise AssertionError("Input must only be traversed once")
                self.iterated = True
                return iter(self.values)

        self.assertEqual(paired_latency(SingleTraversal(rows)), expected)

    def test_records_and_input_order_are_not_modified(self):
        excluded = sample()
        excluded["alignment"] = "different"
        invalid = self.row(True, 1)
        rows = [self.row(0, 9), excluded, self.row(8, 0), invalid, self.row(2, 2)]
        before = deepcopy(rows)
        identities = [id(row) for row in rows]
        paired_latency(rows)
        self.assertEqual(rows, before)
        self.assertEqual([id(row) for row in rows], identities)


class UsageSummaryTest(unittest.TestCase):
    def test_empty_and_none_only(self):
        expected = {
            "attempts": 0,
            "ok": 0,
            "failures": {},
            "with_usage": 0,
            "input_tokens": None,
            "output_tokens": None,
        }
        self.assertEqual(usage_summary([]), expected)
        self.assertEqual(usage_summary(iter([None, None])), expected)

    def test_mixed_results(self):
        attempts = iter(
            [
                {"status": "ok", "input": 3, "output": 9},
                None,
                {"status": "timeout", "input": 2, "output": 0},
                {"status": "timeout"},
                {"status": "error", "input": 5},
                {"status": "ok"},
            ]
        )
        self.assertEqual(
            usage_summary(attempts),
            {
                "attempts": 5,
                "ok": 2,
                "failures": {"timeout": 2, "error": 1},
                "with_usage": 2,
                "input_tokens": 5,
                "output_tokens": 9,
            },
        )

    def test_invalid_counts_are_not_usage(self):
        attempts = [
            {"status": "ok", "input": True, "output": 1},
            {"status": "ok", "input": -1, "output": 1},
            {"status": "ok", "input": 1.0, "output": 1},
            {"status": "ok", "input": "1", "output": 1},
            {"status": "ok", "input_tokens": 1, "output_tokens": 1},
        ]
        result = usage_summary(attempts)
        self.assertEqual(result["attempts"], 5)
        self.assertEqual(result["with_usage"], 0)
        self.assertIsNone(result["input_tokens"])
        self.assertIsNone(result["output_tokens"])

    def test_csv_shows_partial_or_invalid_usage_as_unknown(self):
        from shadowgauge.report import token

        for value in (None, True, -1, "3"):
            self.assertEqual(token({"input": value, "output": 2}), "—")
            self.assertEqual(token({"input": 2, "output": value}), "—")
        self.assertEqual(token({"input": 0, "output": 0}), 0)

    def test_zero_usage_is_complete(self):
        result = usage_summary([{"status": "ok", "input": 0, "output": 0}])
        self.assertEqual(result["with_usage"], 1)
        self.assertEqual(result["input_tokens"], 0)
        self.assertEqual(result["output_tokens"], 0)


class JudgeComparisonTests(unittest.TestCase):
    def row(self, judge="claude-opus-5.5", a="gpt-6.1-sol", b="claude-sonnet-5-5", **updates):
        row = sample()
        row["a"]["model"] = a
        row["b"]["model"] = b
        row.update(kind="feature", judge_model=judge)
        row.update(updates)
        return row

    def test_three_way_identity_uses_actual_model_not_route_or_config(self):
        for row, expected in [
            (self.row(), "neither"),
            (self.row(a="Claude Opus 5.5"), "native_only"),
            (self.row(b="anthropic/claude-opus-5-5"), "candidate_only"),
            (self.row(a="Claude Opus 5.5", b="claude-opus-5-5"), "both"),
            (self.row(a="other", b="other"), "neither"),
            (self.row(a=None, requested_worker_model="swift"), "unknown"),
            (self.row(judge=None), "unknown"),
            (self.row(b="router/code"), "unknown"),
            (self.row(b="auto"), "unknown"),
            (self.row(a="autocoder-7b", judge="AutoCoder-7B"), "native_only"),
            (self.row(b=None), "unknown"),
        ]:
            with self.subTest(expected=expected, row=row):
                self.assertEqual(judge_group(row), expected)
                self.assertEqual(primary_comparison(row), expected == "neither")

    def test_client_alias_cannot_establish_distinct_model_against_response(self):
        from shadowgauge.shadow_review import parent_group

        row = self.row(cli_pair=True, judge_model_source="post_tool_use")
        row["parent_model"] = row["judge_model"]
        row["a"]["model_source"] = "response"
        self.assertEqual(judge_group(row), "unknown")
        self.assertEqual(parent_group(row), "unknown")
        self.assertFalse(primary_comparison(row))
        row["judge_model_source"] = "response"
        self.assertTrue(primary_comparison(row))

    def test_mixed_worker_models_must_all_differ_from_the_reviewer(self):
        from shadowgauge.shadow_review import parent_group, parent_overlap

        for arm, models, expected in [
            ("b", ["other", "Claude Opus 5.5"], "candidate_only"),
            ("a", ["claude-opus-5-5", "worker"], "native_only"),
            ("b", ["other", "auto"], "unknown"),
            ("a", None, "unknown"),
            ("b", "unexpected", "unknown"),
        ]:
            row = self.row()
            row["parent_model"] = row["judge_model"]
            row[arm]["models"] = models
            self.assertEqual(judge_group(row), expected)
            self.assertEqual(parent_group(row), expected)
            self.assertNotEqual(parent_overlap(row), "different")
            self.assertFalse(primary_comparison(row))
        row = self.row()
        row["b"]["model_incomplete"] = True
        self.assertEqual(judge_group(row), "unknown")

    def test_only_valid_live_native_reviews_enter_cohorts(self):
        rows = [
            self.row(),
            self.row(fixture=True),
            self.row(mode="api"),
            self.row(alignment="unknown"),
            self.row(b=None),
            self.row(judge="GPT-6.1 Sol"),
            self.row(b="claude-opus-5-5"),
        ]
        stats = paired_summary(rows, [])
        groups = stats["judge_groups"]
        self.assertEqual(groups["neither"]["valid"], 1)
        self.assertEqual(sum(g["valid"] for g in groups.values()), 4)
        self.assertEqual(stats["judge_overlap"]["different"]["valid"], 3)
        self.assertEqual(stats["judge_overlap"]["same"]["valid"], 1)
        self.assertIsNone(groups["both"]["selection_rate"]["a"])
        self.assertFalse(any(primary_comparison(r) for r in rows[1:]))

    def test_selection_not_win_or_confirmed_edit(self):
        rows = [
            self.row(),
            self.row(decision="tie", selected="b", stage="selected"),
            self.row(decision="combined", selected=None, stage="decided"),
            self.row(decision="reject", selected=None, stage="decided"),
            self.row(kind="answer", decision="b", selected="b", stage="decided"),
        ]
        primary = paired_summary(rows, [])["judge_groups"]["neither"]
        self.assertEqual(primary["verdicts"]["b"], 1)
        self.assertEqual(primary["selected"], {"a": 1, "b": 2})
        self.assertEqual(primary["selection_rate"], {"a": 0.2, "b": 0.4})
        self.assertEqual(primary["verified_edits"], {"a": 1})

    def test_identical_outputs_preserve_decisions_without_exclusive_credit(self):
        rows = [
            self.row(identical=True, opportunity="t"),
            self.row(identical=True, opportunity="t", decision="tie", selected="b"),
        ]
        stats = paired_summary(rows, [(1, "eligible", True, "t")])
        primary = stats["judge_groups"]["neither"]
        self.assertEqual(primary["selected"], {"a": 0, "b": 0})
        self.assertEqual(primary["identical_choices"], 2)
        self.assertEqual(measure(rows), (2, 2, {"same": 1, "tie": 1}, {"same": 2}))
        for group in (stats, primary, stats["last_request"]):
            self.assertEqual(group["verified_edits"], {"same": 2})
        self.assertEqual(rows[0]["decision"], "a")
        self.assertEqual(rows[1]["selected"], "b")

    def test_requested_agent_is_not_evidence_of_actual_model_change(self):
        policy = "shadowgauge-light:gpt-5.6-luna"
        named = [
            self.row(worker_strategy="encouraged", worker_policy=policy, a=model)
            for model in ("gpt-5.6-luna", "claude-opus-5.5", None)
        ]
        for r in named:
            r["a"].update(
                task_agent="shadowgauge-light", task_model=None, dispatch_model="claude-opus-5.5"
            )
        original = self.row(worker_strategy="encouraged")
        report = paired_summary([original] + named, [])["worker_experiment"]["encouraged"]
        self.assertEqual(report["by_policy"]["generic"]["started"], 1)
        current = report["by_policy"][policy]
        self.assertEqual(current["light_dispatches"], 3)
        self.assertEqual(current["explicit_model_requests"], 0)
        self.assertEqual(current["models_observed"], 2)
        self.assertEqual(current["different_model"], 1)
        self.assertEqual(current["primary"], 1)

    def test_catalog_distinguishes_choices_requests_and_execution_from_prior_policy(self):
        from shadowgauge.report import experiment_section

        old = self.row(worker_strategy="encouraged", worker_policy="free_choice")
        free = [
            self.row(worker_strategy="encouraged", worker_policy="catalog_dispatch", a=model)
            for model in ("first", "parent", "third")
        ]
        for r, wanted in zip(free, ("first", "second", None)):
            r["a"].update(task_model=wanted, dispatch_model="parent")
        free[2].update(worker_choice="intent", worker_options=3)
        free[0].update(worker_choice="first", worker_options=2)
        groups = paired_summary([old, *free], [])["worker_experiment"]
        current = groups["encouraged"]["by_policy"]["catalog_dispatch"]
        self.assertEqual(current["catalogs_reported"], 2)
        self.assertEqual(current["parent_choices"], {"intent": 1, "first": 1})
        self.assertEqual(current["choices_observed"], 2)
        self.assertEqual(current["choices_matched"], 1)
        self.assertEqual(current["requested_models"], {"first": 1, "second": 1})
        self.assertEqual(current["executed_models"], {"first": 1, "parent": 1, "third": 1})
        self.assertEqual(current["different_model"], 2)
        self.assertEqual(current["started"], 3)
        main, history = experiment_section(groups).split("Past model-selection policies")
        self.assertNotIn("free_choice", main)
        self.assertIn("intent × 1", main)
        self.assertIn("second × 1", main)
        self.assertIn("free_choice", history)

    def test_switching_requires_one_observed_execution_model(self):
        rows = [
            self.row(a="worker", worker_choice="worker", worker_strategy="encouraged")
            for _ in range(4)
        ]
        for row in rows:
            row["a"]["dispatch_model"] = "parent"
        rows[0]["a"]["models"] = ["worker", "other"]
        rows[1]["a"]["model_incomplete"] = True
        rows[2]["a"]["models"] = ["worker", "auto"]
        rows[3]["a"].update(model="Worker", models=["Worker", "worker"])
        results = paired_summary(rows, [])["worker_experiment"]["encouraged"]
        for label in ("models_observed", "different_model", "choices_observed", "choices_matched"):
            self.assertEqual(results[label], 1)
        self.assertEqual(results["executed_models"], {"worker": 1})
        self.assertEqual(results["started"], 4)

    def test_assignment_counts_dont_condition_on_winner_or_model_change(self):
        changed = self.row(worker_strategy="encouraged", assignment_ts=100)
        changed["a"].update(dispatch_model="parent", task_model="GPT-6.1 Sol")
        unchanged = self.row(worker_strategy="encouraged", alignment="different", assignment_ts=100)
        unchanged["a"].update(dispatch_model="GPT-6.1 Sol", task_model=None)
        missing = self.row(worker_strategy="default", a={"status": "error"}, assignment_ts=100)
        prior = self.row(worker_strategy="default", assignment_ts=1)
        groups = paired_summary(
            [changed, unchanged, missing, prior, self.row()],
            [],
            assignments={"default": 2, "encouraged": 3},
            since=10,
        )["worker_experiment"]
        group = groups["encouraged"]
        self.assertEqual(
            [
                group[k]
                for k in (
                    "assigned",
                    "started",
                    "models_observed",
                    "different_model",
                    "explicit_model_requests",
                    "valid",
                    "primary",
                )
            ],
            [3, 2, 2, 1, 1, 1, 1],
        )
        self.assertEqual(group["different_rate"], 0.5)
        self.assertEqual(groups["default"]["started"], 1)
        self.assertIsNone(groups["default"]["different_rate"])
