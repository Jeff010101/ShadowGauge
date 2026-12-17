"""Unit tests for paired evaluation statistics."""

import unittest
from copy import deepcopy

from shadowgauge.metrics import exclusion, measure, paired_latency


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
