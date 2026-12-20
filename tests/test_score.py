"""A saved M1 export can be scored without its original installation."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge import shadow_review
from shadowgauge.cli_pairs import observation
from shadowgauge.metrics import incomplete_delivery
from shadowgauge.report import shadow_section
from shadowgauge.score import score_export


def pair(seq, **kwargs):
    return {
        "ts": 1_700_000_000 + seq,
        "id": f"private-id-{seq}",
        "source": "delegate",
        "handoff": "review",
        "comparable": True,
        "parity": True,
        "parent_model": "private-judge",
        "review_model": kwargs.get("parent_model", "private-judge"),
        "a": {"status": "ok", "model": "private-native", "host_total_tokens": 42},
        "b": {"status": "ok", "model": "private-candidate", "input": 4, "output": 5, "calls": 1},
        "quality": "equal",
        "acceptable": "both",
        "parent_vote": "a",
        "lead_ms": -10,
        **kwargs,
    }


class ScoreTest(unittest.TestCase):
    def test_one_sided_and_invalid_workers_count_usage_without_creating_wins(self):
        rows = [
            pair(1, handoff="native", b={"status": "invalid", "input": 40, "output": 0}),
            pair(2, handoff="recover", a={"status": "invalid"}),
            pair(3, handoff="continue", a=None, b={"status": "invalid", "input": 25}),
            pair(4, source="passive"),
            pair(5, source="parent"),
            pair(6, source="replay"),
        ]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        stats = shadow_review.summary(rows)
        page = shadow_section(stats, rows, root)
        score = score_export(root / "shadow.csv")
        expected = {
            "a": {"with_tokens": 1, "total_tokens": 42},
            "b": {"with_tokens": 2, "total_tokens": 49},
        }
        self.assertEqual(stats["handoff"]["worker_usage"], expected)
        self.assertEqual(score["worker_usage"], expected)
        self.assertEqual(score["workers"]["pairs"], 0)
        self.assertEqual(stats["handoff"]["paths"]["recover"], 1)
        self.assertEqual(stats["handoff"]["recovered"], 0)
        self.assertIn("API-only delivery", page)
        self.assertIn("2/3</td><td>49", page)

    def test_repeat_diagnostic_does_not_publish_inputs_or_discount_attempts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [
            pair(i, started=True, opportunity="private-turn", brief_sha256="private-digest")
            for i in range(3)
        ]
        stats = shadow_review.summary(rows)
        page = shadow_section(stats, rows, root)
        self.assertIn("2 of 3 checked launches repeated", page)
        self.assertEqual(stats["reviewed"], 3)
        for text in (page, (root / "shadow.csv").read_text("utf-8-sig")):
            self.assertNotIn("private-digest", text)
            self.assertNotIn("private-turn", text)

    def export(self, rows):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        summary = shadow_review.summary(rows)
        shadow_section(summary, rows, root)
        return root / "shadow.csv", summary

    def test_round_trip_matches_ledgers_and_discloses_no_identifiers(self):
        rows = [
            pair(1, selected="a", verified=True),
            pair(2, selected="same", identical=True, verified=False),
            pair(3, parent_vote="combined", read_only=True, parent_model="private-native"),
            pair(4, selected="b", verified=True, parent_vote="b", applied_before_choice=True),
            pair(5, handoff="native", verdict="b"),
            pair(6, parity=False, comparable=False),
            pair(7, handoff="native", b={"status": "invalid"}),
            pair(8, source="parent"),
            pair(9, source="replay"),
            pair(10, source="passive"),
        ]
        path, summary = self.export(rows)
        before = path.read_bytes()
        out = score_export(path)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("private", json.dumps(out))
        self.assertEqual(out["recorded_delegations"], 7)
        self.assertEqual((out["native_ok"], out["api_ok"], out["completed_pairs"]), (7, 6, 6))
        self.assertEqual(out["workers"], summary["worker_comparison"])
        self.assertEqual(out["late_verdicts"], {"b": 1})
        h = summary["handoff"]
        self.assertEqual(out["live"], dict(h["ratings"]["all"], adopted=h["adopted"]))
        self.assertEqual(out["live"]["choices_when_both_equal"], {"a": 1, "same": 1, "mix": 1})
        self.assertEqual(
            out["distinct_reviewer"], dict(h["ratings"]["different"], adopted=h["primary_adopted"])
        )

    def test_legacy_headers_preserve_counters_and_only_attributable_choices(self):
        native = dict(pair(1)["a"], usage_source="codex_turn", host_total_tokens=17)
        matches = dict.fromkeys(shadow_review.FILE_MATCH_KEYS, 0)
        path, _ = self.export(
            [
                pair(1, a=native, selected="a", verified=True),
                pair(2, selected="same", identical=True, verified=False),
                pair(3, parent_vote="b", selected="unmatched", file_matches=dict(matches, a=1)),
                pair(4, parent_vote="b", quality="b"),
                pair(5, parent_vote="tie"),
                pair(6, handoff="native", selected="a", verified=True),
            ]
        )
        current = score_export(path)
        for field in ("A usage source", "Identical proposals"):
            with path.open(encoding="utf-8-sig", newline="") as f:
                data = list(csv.reader(f))
            index = data[0].index(field)
            with path.open("w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerows(row[:index] + row[index + 1 :] for row in data)
            old = score_export(path)
            workers = old["workers"]
            self.assertNotIn("codex_turn", workers["tokens"])
            self.assertEqual(workers["tokens"]["host_total"], {"pairs": 6, "a": 227, "b": 54})
            self.assertEqual(old["verified_by_delivery"], current["verified_by_delivery"])
            self.assertEqual(old["live"]["quality"], current["live"]["quality"])
            if field == "A usage source":
                self.assertEqual(old["live"], current["live"])
        self.assertEqual(old["live"]["adopted"], {"a": 1, "b": 0})
        self.assertEqual(
            old["live"]["choice"],
            {
                "a": 1,
                "b": 1,
                "same": 1,
                "tie": 1,
                "mix": 0,
                "reject": 0,
                "unknown": 1,
            },
        )
        self.assertEqual(old["distinct_reviewer"], old["live"])

    def test_file_matches_round_trip_and_old_exports_lack_them(self):
        matches = {k: i + 1 for i, k in enumerate(shadow_review.FILE_MATCH_KEYS)}
        path, summary = self.export([pair(1, file_matches=matches), pair(2, file_matches=matches)])
        out = score_export(path)
        self.assertIsNotNone(out["file_matches"])
        self.assertEqual(out["file_matches"], summary["handoff"]["file_matches"])
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        drop = {i for i, n in enumerate(rows[0]) if n.startswith("Files ")}
        self.assertEqual(len(drop), len(shadow_review.FILE_MATCH_KEYS) + 1)
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([c for i, c in enumerate(r) if i not in drop] for r in rows)
        old = score_export(path)
        self.assertIsNone(old["file_matches"])
        self.assertEqual(old["live"], out["live"])

    def test_combined_files_round_trip_and_old_exports_lack_them(self):
        matches = dict.fromkeys(shadow_review.FILE_MATCH_KEYS, 0)
        matches["other"] = 2
        base = [pair(i, file_matches=matches, selected="unmatched", verified=False) for i in (1, 2)]
        plain, _ = self.export(base)
        edits = [dict(r, combined_files=1) for r in base]
        path, summary = self.export(edits)
        out = score_export(path)
        self.assertEqual(out["combined_files"], 2)
        self.assertEqual(out["combined_files"], summary["handoff"]["combined_files"])
        self.assertEqual(out["live"]["adopted"], {"a": 0, "b": 0})
        self.assertIn(
            "contributions to combined files (2)", shadow_section(summary, edits, path.parent)
        )
        ref = score_export(plain)
        for key in ("live", "file_matches", "verified_by_delivery", "distinct_reviewer"):
            self.assertEqual(out[key], ref[key])
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        pos = rows[0].index("Files combined")
        self.assertEqual(rows[0][pos - 1], "Files " + shadow_review.FILE_MATCH_KEYS[-1])
        for bad in ("x", "-1"):
            rows[1][pos] = bad
            with path.open("w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerows(rows)
            with self.assertRaisesRegex(ValueError, "Invalid counter"):
                score_export(path)
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:pos] + r[pos + 1 :] for r in rows)
        old = score_export(path)
        self.assertIsNone(old["combined_files"])
        self.assertEqual(old["live"], out["live"])
        self.assertEqual(old["file_matches"], out["file_matches"])

    def test_file_counts_require_a_complete_readback_in_a_live_comparison(self):
        matches = dict.fromkeys(shadow_review.FILE_MATCH_KEYS, 0)
        matches["other"] = 1
        path, _ = self.export(
            [
                pair(1, file_matches=matches),
                pair(2, file_matches={"a": 2}),
                pair(3, file_matches=matches, parity=False),
                pair(4, file_matches=matches, applied_before_choice=True),
            ]
        )
        self.assertEqual(score_export(path)["file_matches"], matches)

    def test_file_matches_do_not_affect_adoption(self):
        matches = {k: 5 for k in shadow_review.FILE_MATCH_KEYS}
        base = [pair(1, selected="a", verified=True), pair(2, parent_vote="b")]
        plain, _ = self.export(base)
        rich, _ = self.export([dict(r, file_matches=matches) for r in base])
        a, b = score_export(plain), score_export(rich)
        self.assertEqual(a["live"], b["live"])
        self.assertEqual(a["verified_by_delivery"], b["verified_by_delivery"])
        self.assertEqual(a["distinct_reviewer"], b["distinct_reviewer"])

    def test_late_judge_is_independent_of_parent_and_missing_on_older_exports(self):
        def late(i, **kw):
            return pair(i, handoff="native", verdict="b", **kw)

        path, summary = self.export(
            [
                late(1, judge_model="distinct", parent_model="private-native"),
                late(2, judge_model="private-native"),
                late(3, judge_model="private-candidate"),
                late(4, judge_model="distinct", comparable=False),
                late(5, judge_model="distinct", parity=False),
                late(6),
                pair(7, judge_model="distinct", verdict="a"),
            ]
        )
        scored = score_export(path)
        self.assertEqual(scored["late_distinct"], {"b": 1})
        self.assertEqual(scored["late_distinct"], summary["handoff"]["late_distinct"])
        self.assertEqual(scored["late_verdicts"], {"b": 6})
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        pos = rows[0].index("Late judge group")
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:pos] + r[pos + 1 :] for r in rows)
        old = score_export(path)
        self.assertEqual(old["late_distinct"], {})
        self.assertEqual(old["late_verdicts"], scored["late_verdicts"])

    def test_single_deliveries_are_preserved_outside_preferences(self):
        failed = {"status": "failed"}
        path, summary = self.export(
            [
                pair(1, handoff="native", b=failed, selected="a", verified=True),
                pair(2, handoff="recover", a=failed, selected="b", verified=True),
                pair(3, applied_before_choice=True, selected="b", verified=True),
            ]
        )
        out = score_export(path)
        counts = out["verified_by_delivery"]
        self.assertEqual(counts, summary["handoff"]["verified_by_delivery"])
        self.assertEqual(counts["native"]["a"], 1)
        self.assertEqual(counts["recover"]["b"], 1)
        self.assertEqual(counts["pre_applied"]["b"], 1)
        self.assertEqual(out["live"]["adopted"], {"a": 0, "b": 0})

    def test_distinct_reviewer_requires_decision_evidence_even_in_older_exports(self):
        rows = [
            pair(1, review_model=None, selected="a", verified=True),
            pair(
                2,
                parent_model="private-native",
                review_model="independent",
                selected="b",
                verified=True,
            ),
        ]
        path, summary = self.export(rows)
        h = summary["handoff"]
        self.assertEqual(h["ratings"]["unknown"]["reviews"], 1)
        self.assertEqual(h["primary_adopted"], {"a": 0, "b": 1})
        self.assertEqual(h["adopted"], {"a": 1, "b": 1})
        self.assertEqual(score_export(path)["distinct_reviewer"]["adopted"], h["primary_adopted"])
        with path.open(encoding="utf-8-sig", newline="") as f:
            table = list(csv.reader(f))
        table[1][table[0].index("Model group")] = "different"
        for source, expected in (("", 1), ("response", 2), ("post_tool_use", 2)):
            table[1][table[0].index("Parent model evidence")] = source
            with path.open("w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerows(table)
            out = score_export(path)
            self.assertEqual(out["distinct_reviewer"]["reviews"], expected)
            self.assertEqual(out["live"]["reviews"], 2)

    def test_cli_rater_evidence_preserves_the_mixed_model_source_guard(self):
        rows = []
        for i, (judge, worker) in enumerate(
            (
                ("response", "response"),
                ("post_tool_use", "post_tool_use"),
                ("response", "post_tool_use"),
                (None, "response"),
            )
        ):
            r = pair(
                i,
                cli_pair=True,
                kind="fix",
                stage="verified",
                decision="a",
                selected="a",
                alignment="matched",
                judge_model="judge",
                judge_model_source=judge,
                review_ts=1,
            )
            r["a"].update(context="shared_only", model_source=worker)
            rows.append(observation(r))
        path, stats = self.export(rows)
        self.assertEqual(stats["handoff"]["ratings"]["unknown"]["reviews"], 2)
        self.assertEqual(stats["handoff"]["primary_adopted"], {"a": 2, "b": 0})
        self.assertEqual(score_export(path)["distinct_reviewer"]["reviews"], 2)

    def test_parent_choice_is_separate_from_adoption(self):
        path, original = self.export(
            [
                pair(1, quality="b", acceptable="b"),
                pair(2, parent_vote="b", parent_model="private-native"),
                pair(3, identical=True),
                pair(4, parent_vote="combined"),
                pair(5, parent_vote="tie", read_only=True),
                pair(6, parent_vote="reject"),
                pair(7, parent_vote=None, verified=True, selected="a"),
                pair(8, applied_before_choice=True),
                pair(9, handoff="native", verdict="a"),
                pair(10, parity=False, comparable=False),
                pair(11, b={"status": "invalid"}),
            ]
        )
        out = score_export(path)
        expected = dict.fromkeys(("a", "b", "same", "mix", "tie", "reject", "unknown"), 1)
        self.assertEqual(out["live"]["choice"], expected)
        self.assertEqual(original["handoff"]["ratings"]["all"]["choice"], expected)
        self.assertEqual(original["handoff"]["applied_before_choice"], 1)
        self.assertEqual(out["distinct_reviewer"]["choice"], dict(expected, b=0))
        self.assertEqual(out["live"]["adopted"], {"a": 1, "b": 0})

    def test_equal_quality_keeps_parent_b_choice_when_readback_verifies_a(self):
        path, _ = self.export(
            [
                pair(
                    1,
                    quality="equal",
                    acceptable="both",
                    parent_vote="b",
                    selected="a",
                    verified=True,
                )
            ]
        )
        live = score_export(path)["live"]
        self.assertEqual(live["choice"]["b"], 1)
        self.assertEqual(live["choices_when_both_equal"], {"b": 1})
        self.assertEqual(live["adopted"], {"a": 1, "b": 0})

    def test_model_selection_tracks_unused_suggestions_and_failed_deliveries(self):
        path, summary = self.export(
            [
                pair(1, worker_strategy="default", worker_suggested=True),
                pair(
                    2,
                    worker_strategy="encouraged",
                    worker_suggested=False,
                    parent_model="private-native",
                ),
                pair(
                    3,
                    worker_strategy="encouraged",
                    worker_suggested=True,
                    worker_choice="offered",
                    a={"status": "failed"},
                ),
                pair(
                    4,
                    worker_strategy="encouraged",
                    worker_choice="withdrawn",
                    worker_options=2,
                    choice_withdrawn=True,
                ),
                pair(5, worker_strategy="pinned", worker_choice="fixed"),
                pair(
                    6, worker_strategy="default", a={"status": "ok"}, review_model="private-native"
                ),
            ]
        )
        expected = {
            "default": {
                "assigned": 2,
                "suggestion_known": 1,
                "suggested": 1,
                "request_known": 1,
                "requested": 0,
                "observed": 1,
                "different": 1,
            },
            "encouraged": {
                "assigned": 3,
                "suggestion_known": 3,
                "suggested": 2,
                "request_known": 3,
                "requested": 1,
                "observed": 2,
                "different": 1,
            },
        }
        self.assertEqual(summary["handoff"]["model_selection"], expected)
        self.assertEqual(score_export(path)["model_selection"], expected)
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        n = rows[0].index("Model suggested")
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:n] for r in rows)
        old = score_export(path)["model_selection"]["encouraged"]
        self.assertEqual(old["assigned"], 3)
        self.assertEqual(
            (old["suggestion_known"], old["request_known"], old["observed"]), (0, 0, 0)
        )

    def test_matching_visible_context_alone_does_not_make_environments_equal(self):
        path, _ = self.export([pair(1, parity=False, comparable=True, parent_vote="b")])
        result = score_export(path)
        self.assertEqual(result["workers"]["pairs"], 0)
        for cohort in ("live", "distinct_reviewer"):
            self.assertEqual(result[cohort]["reviews"], 0)
            self.assertEqual(sum(result[cohort]["choice"].values()), 0)

    def test_incomplete_multi_call_usage_and_legacy_header(self):
        b = {"status": "ok", "calls": 2, "input": 4, "output": 5}
        path, summary = self.export(
            [pair(1), pair(2, b=dict(b, usage_calls=2)), pair(3, b=dict(b, usage_calls=1))]
        )
        self.assertEqual(score_export(path)["workers"], summary["worker_comparison"])
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        start = rows[0].index("B calls with usage")
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:start] for r in rows)
        out = score_export(path)
        self.assertEqual(out["workers"]["missing_tokens"], 2)
        self.assertEqual(out["workers"]["unknown_scope_tokens"]["host_total"]["a"], 42)
        self.assertEqual(out["workers"]["tokens"], {})

    def test_missing_counters_are_split_by_worker(self):
        ok = {"status": "ok"}
        b = {"status": "ok", "input": 4, "output": 5}
        rows = [
            pair(1),
            pair(2, a=ok),
            pair(3, b=ok),
            pair(4, a=ok, b=ok),
            pair(5, b=dict(b, input=0, output=0, calls=1)),
            pair(6, a={"status": "ok", "host_total_tokens": 0}),
            pair(7, b=dict(b, calls=2, usage_calls=1)),
            pair(8, a=ok, b=dict(b, calls=2, usage_calls=1)),
        ]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        summary = shadow_review.summary(rows)
        page = shadow_section(summary, rows, root)
        workers = summary["worker_comparison"]
        self.assertEqual(workers["pairs"], 8)
        self.assertEqual(workers["missing_tokens"], 5)
        self.assertEqual(
            (workers["native_only_missing"], workers["api_only_missing"], workers["both_missing"]),
            (1, 2, 2),
        )
        self.assertIn("5 lacked complete token counts", page)
        self.assertIn(
            "Of these, 1 lacked native counts only, 2 lacked API counts only, and 2 lacked both.",
            page,
        )
        self.assertEqual(score_export(root / "shadow.csv")["workers"], workers)

    def test_redispatched_usage_is_kept_apart(self):
        rows = [
            pair(1),
            dict(pair(2), retried=True),
            dict(pair(3, a={"status": "ok", "host_total_tokens": 0}), retried=True),
            dict(pair(4, a={"status": "ok"}), retried=True),
        ]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        summary = shadow_review.summary(rows)
        page = shadow_section(summary, rows, root)
        workers = summary["worker_comparison"]
        self.assertEqual(workers["tokens"]["host_total"]["pairs"], 1)
        self.assertEqual(workers["redispatched_tokens"]["host_total"]["pairs"], 2)
        self.assertEqual(workers["missing_tokens"], 1)
        self.assertEqual(workers["redispatch_unknown"], 0)
        self.assertIn("Redispatched, final worker only", page)
        self.assertEqual(workers["redispatched"], 3)
        self.assertEqual(
            workers["redispatched_tokens"]["host_total"], {"pairs": 2, "a": 42, "b": 18}
        )
        self.assertEqual(score_export(root / "shadow.csv")["workers"], workers)
        path = root / "shadow.csv"
        with path.open(encoding="utf-8-sig", newline="") as f:
            data = list(csv.reader(f))
        col = data[0].index("Native redispatched")
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:col] + r[col + 1 :] for r in data)
        old = score_export(path)["workers"]
        self.assertEqual(old["redispatch_unknown"], 4)
        self.assertEqual(old["redispatched_tokens"], {})
        self.assertEqual(old["tokens"], {})
        self.assertEqual(old["unknown_scope_tokens"]["host_total"], {"pairs": 3, "a": 84, "b": 27})
        self.assertEqual(old["timed"], workers["timed"])

    def test_redispatched_and_normal_codex_turn_usage_stay_separate(self):
        native = {"status": "ok", "usage_source": "codex_turn", "host_total_tokens": 42}
        rows = [
            pair(1, a=native),
            pair(
                2,
                a=dict(native, host_total_tokens=17),
                b={"status": "ok", "input": 8, "output": 2},
                retried=True,
            ),
        ]
        path, summary = self.export(rows)
        workers = score_export(path)["workers"]
        self.assertEqual(workers, summary["worker_comparison"])
        self.assertEqual(workers["timed"], 2)
        self.assertEqual(workers["tokens"]["codex_turn"], {"pairs": 1, "a": 42, "b": 9})
        self.assertEqual(
            workers["redispatched_tokens"]["codex_turn"], {"pairs": 1, "a": 17, "b": 10}
        )

    def test_missing_counter_breakdown_hidden_when_complete(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [pair(1), pair(2)]
        summary = shadow_review.summary(rows)
        page = shadow_section(summary, rows, root)
        workers = summary["worker_comparison"]
        self.assertEqual(workers["missing_tokens"], 0)
        self.assertEqual(
            (workers["native_only_missing"], workers["api_only_missing"], workers["both_missing"]),
            (0, 0, 0),
        )
        self.assertNotIn("lacked native counts only", page)
        self.assertEqual(score_export(root / "shadow.csv")["workers"], workers)

    def test_changed_readback_does_not_erase_a_valid_preference(self):
        path, _ = self.export([pair(1, selected="unmatched", parent_vote="b")])
        live = score_export(path)["live"]
        self.assertEqual(live["choice"]["b"], 1)
        self.assertEqual(live["adopted"], {"a": 0, "b": 0})

    def test_missing_delivery_cannot_earn_votes_or_identical_edits_a_unique_match(self):
        path, summary = self.export(
            [
                pair(1, b={"input": 4}, parent_vote="b"),
                pair(2, a={}, read_only=True),
                pair(3, identical=True, verified=True, selected="a"),
                pair(4, selected="b", verified=True),
            ]
        )
        out = score_export(path)
        h = summary["handoff"]
        self.assertEqual(out["live"], dict(h["ratings"]["all"], adopted=h["adopted"]))
        self.assertEqual(h["ratings"]["all"]["reviews"], 2)
        self.assertEqual(h["adopted"], {"a": 0, "b": 1})
        self.assertEqual(h["unattributed"], 1)

    def test_input_gaps_round_trip_without_changing_choices(self):
        path, summary = self.export(
            [
                pair(1, input_gaps=["private_hints", "observed_tools"], parity=False),
                pair(2, input_gaps=["private_hints"], parity=False),
                pair(3, input_gaps=["partial_review"], handoff="native"),
                pair(4, selected="b", verified=True),
            ]
        )
        evidence = score_export(path)
        self.assertEqual(evidence["input_gaps"], {"private_hints": 2, "observed_tools": 1})
        self.assertEqual(evidence["input_gaps"], summary["handoff"]["input_gaps"])
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        pos = rows[0].index("Input gaps")
        rows[1][pos] += " arbitrary_text private_hints"
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)
        self.assertEqual(score_export(path), evidence)
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(r[:pos] + r[pos + 1 :] for r in rows)
        old = score_export(path)
        self.assertIsNone(old["input_gaps"])
        self.assertEqual(old["live"], evidence["live"])

    def test_both_incomplete_views_survive_export_in_either_order(self):
        rows = []
        for idx, first in enumerate(("worker", "review")):
            pages = dict.fromkeys([first, "worker", "review"], (1, 2))
            row = pair(
                idx,
                kind="test",
                stage="selected",
                review_ts=1,
                decision="a",
                alignment="matched",
                pages=pages,
            )
            row["a"]["context"] = "shared_only"
            out = observation(row)
            self.assertEqual(out["input_gaps"], ["partial_brief", "partial_review"])
            self.assertEqual(incomplete_delivery(row), out["input_gaps"][idx])
            self.assertEqual(out["reason"], incomplete_delivery(row))
            self.assertFalse(out["parity"])
            rows.append(out)
        path, summary = self.export(rows)
        counts = {"partial_brief": 2, "partial_review": 2}
        self.assertEqual(summary["handoff"]["input_gaps"], counts)
        self.assertEqual(score_export(path)["input_gaps"], counts)

    def test_unchecked_edit_choice_is_distinct_from_mismatch_or_adoption(self):
        path, summary = self.export(
            [
                pair(1, read_only=False),
                pair(2, selected="unmatched", verified=False),
                pair(3, read_only=True),
                pair(4, parent_vote=None),
                pair(5, selected="b", parent_vote="b", verified=True),
                pair(6, readback="observed"),
                pair(7, handoff="native"),
            ]
        )
        with path.open(encoding="utf-8-sig") as source:
            records = list(csv.DictReader(source))
        self.assertEqual([r["Readback"] for r in records].count("not_observed"), 1)
        self.assertEqual(summary["handoff"]["choices_without_readback"], 1)
        result = score_export(path)
        self.assertEqual(result["choices_without_readback"], 1)
        self.assertEqual(result["live"]["adopted"], {"a": 0, "b": 1})
        # An earlier export kept the parent choice but had no explicit readback label.
        text = path.read_text("utf-8-sig")
        path.write_text(text.replace("not_observed", "—"), encoding="utf-8-sig")
        self.assertEqual(score_export(path)["choices_without_readback"], 1)

    def test_review_usage_covers_all_delegations_and_is_null_on_older_exports(self):
        judge = {"judge_status": "ok", "judge_calls": 2, "judge_usage_calls": 2}
        audit = {"audit_status": "ok", "audit_calls": 2, "audit_usage_calls": 1}
        rows = [
            pair(1, **judge, judge_known_tokens=30),
            pair(2, **audit, audit_known_tokens=7, applied_before_choice=True),
            pair(3, **audit, parity=False, comparable=False),
            pair(4, judge_status="ok", judge_input=0, judge_output=0, b={"status": "invalid"}),
            pair(5, source="replay", **judge, judge_known_tokens=99),
        ]
        path, _ = self.export(rows)
        out = score_export(path)
        self.assertEqual(out["judge_usage"], {"tokens": 30, "with_usage": 3, "calls": 3})
        self.assertEqual(out["audit_usage"], {"tokens": 7, "with_usage": 1, "calls": 4})
        delegates = rows[:4]
        for role in ("judge", "audit"):
            self.assertEqual(out[role + "_usage"], shadow_review.review_usage(delegates, role))
        unknown, _ = self.export([pair(1, **audit)])
        self.assertEqual(
            score_export(unknown)["audit_usage"], {"tokens": None, "with_usage": 0, "calls": 2}
        )
        with path.open(encoding="utf-8-sig", newline="") as f:
            data = list(csv.reader(f))
        keep = [
            i for i, n in enumerate(data[0]) if not n.startswith(("Judge calls", "Audit calls"))
        ]
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([r[i] for i in keep] for r in data)
        old = score_export(path)
        self.assertIsNone(old["judge_usage"])
        self.assertIsNone(old["audit_usage"])

    def test_first_review_timing_includes_native_only_outcomes_and_legacy_exports(self):
        def review(i, delivered, status, finish):
            row = pair(
                i,
                kind="fix",
                stage="selected",
                decision="a",
                alignment="matched",
                handoff=delivered,
                review_ts=10,
                cutoff=9,
                candidate_finished=finish,
                b={"status": status} if status else {},
            )
            row["a"]["context"] = "shared_only"
            return observation(row)

        rows = [
            review(1, "review", "ok", 8),
            review(2, "review", "ok", 9.5),
            review(3, "native", "ok", 11),
            review(4, "native", "http_error", 11),
            review(5, "native", None, None),
            review(6, "native", "ok", 8),
            review(7, "recover", "ok", 7),
        ]
        path, summary = self.export(rows)
        out = score_export(path)
        expected = {"review_lead_samples": 3, "review_lead_ms_median": 500, "ready_between": 1}
        self.assertEqual(out["review_timing"], expected)
        self.assertEqual(
            out["native_only_reasons"],
            {"completed_late": 1, "unsuccessful": 1, "no_result_yet": 1, "not_offered": 1},
        )
        self.assertEqual(out["native_only_reasons"], summary["handoff"]["native_only_reasons"])
        with path.open(encoding="utf-8-sig", newline="") as f:
            data = list(csv.reader(f))
        keep = [
            i
            for i, n in enumerate(data[0])
            if n not in ("CLI native-only reason", "B lead at review ms")
        ]
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([r[i] for i in keep] for r in data)
        old = score_export(path)
        self.assertIsNone(old["review_timing"])
        self.assertIsNone(old["native_only_reasons"])

    def test_completion_timing_agrees_in_html_and_csv(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [pair(i, lead_ms=ms) for i, ms in enumerate((9, 5, 7, -10, 0, None))]
        summary = shadow_review.summary(rows)
        page = shadow_section(summary, rows, root)
        workers = summary["worker_comparison"]
        self.assertEqual(
            (workers["timed"], workers["api_first"], workers["native_first"], workers["tied"]),
            (5, 3, 1, 1),
        )
        self.assertEqual(workers["lead_ms_median"], 5)
        self.assertIn(
            "Of 5 timed tasks, the API finished first on 3, native finished first on 1", page
        )
        self.assertIn("tied at millisecond resolution on 1", page)
        self.assertEqual(score_export(root / "shadow.csv")["workers"], workers)

    def test_acceptance_counts_both_and_excludes_unknown_regardless_of_choice(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rows = [
            pair(1, acceptable="both", parent_vote="a"),
            pair(2, acceptable="both", parent_vote="b"),
            pair(3, acceptable="a"),
            pair(4, acceptable="neither"),
            pair(5, acceptable=None, parent_model="private-native"),
        ]
        page = shadow_section(shadow_review.summary(rows), rows, root)
        self.assertIn("<th>Native acceptance</th><th>API acceptance</th>", page)
        self.assertIn("<td>3/4 (75%)</td><td>2/4 (50%)</td>", page)
        self.assertIn("<td>1</td><td>\u2014</td><td>\u2014</td><td>1</td>", page)

    def test_direct_edit_reviews_round_trip_without_affecting_delegations(self):
        rows = [
            pair(1),
            pair(
                2,
                source="parent",
                verdict="b",
                judge_status="ok",
                judge_input=5,
                judge_output=1,
                partial_inputs=True,
            ),
            pair(
                3,
                source="parent",
                b={
                    "status": "invalid",
                    "ms": 17,
                    "calls": 2,
                    "usage_calls": 1,
                    "input": 6,
                    "output": 3,
                },
            ),
            pair(4, source="parent", b=None),
            pair(5, source="replay", verdict="a"),
            pair(
                6,
                source="parent",
                judge_status="invalid",
                judge_calls=2,
                judge_usage_calls=1,
                judge_known_tokens=7,
            ),
        ]
        path, summary = self.export(rows)
        out = score_export(path)
        self.assertEqual(out["parent"], summary["parent"])
        self.assertEqual(out["parent"]["attempts"], 4)
        self.assertEqual(out["parent"]["by_arm"]["attempts"], 3)
        self.assertEqual(out["parent"]["by_arm"]["total_tokens"], 18)
        self.assertEqual(out["parent"]["judge_usage"], {"calls": 3, "with_usage": 2, "tokens": 13})
        self.assertEqual(out["parent"]["judge_no_verdict"], 1)
        self.assertEqual(out["parent"]["unjudged"], 2)
        self.assertEqual(out["parent"]["verdicts"], {"b": 1})
        self.assertEqual(out["recorded_delegations"], 1)
        self.assertEqual(out["judge_usage"]["calls"], 0)
        self.assertEqual(out["live"]["reviews"], 1)
        html = shadow_section(summary, rows, path.parent)
        self.assertIn("verdict for 1 of 4", html)
        self.assertIn("18 (2/3 attempts)", html)
        self.assertIn("no choice between proposals", html)

        with path.open(encoding="utf-8-sig", newline="") as f:
            data = list(csv.reader(f))
        pos = data[0].index("B Duration ms")
        with path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(row[:pos] + row[pos + 1 :] for row in data)
        self.assertIsNone(score_export(path)["parent"])

    def test_combined_bounds(self):
        matches = dict.fromkeys(shadow_review.FILE_MATCH_KEYS, 0)
        matches["other"] = 1
        oversized = pair(1, file_matches=matches, combined_files=2)
        valid = pair(2, file_matches=matches, combined_files=1)
        path, summary = self.export([oversized, valid])
        out = score_export(path)
        self.assertEqual(summary["handoff"]["combined_files"], 1)
        self.assertEqual(out["combined_files"], 1)
        path, summary = self.export([oversized])
        out = score_export(path)
        self.assertIsNone(summary["handoff"]["combined_files"])
        self.assertIsNone(out["combined_files"])

    def test_combined_excludes_unmatched_inputs(self):
        matches = dict.fromkeys(shadow_review.FILE_MATCH_KEYS, 0)
        matches["other"] = 1
        common = {"file_matches": matches, "combined_files": 1}
        rows = [
            pair(1, parity=False, **common),
            pair(2, applied_before_choice=True, **common),
            pair(3, read_only=True, **common),
            pair(4, selected="unmatched", verified=False, **common),
        ]
        path, summary = self.export(rows)
        out = score_export(path)
        self.assertEqual(summary["handoff"]["combined_files"], 1)
        self.assertEqual(out["combined_files"], 1)
        self.assertEqual(out["live"]["adopted"], {"a": 0, "b": 0})

    def test_reject_incomplete_or_duplicated_rows(self):
        path, _ = self.export([pair(1), pair(1)])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            score_export(path)
        path, _ = self.export([pair(2)])
        with path.open("a", encoding="utf-8") as f:
            f.write("truncated,row\n")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            score_export(path)
        path.write_text("private,columns\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "shadow.csv"):
            score_export(path)
