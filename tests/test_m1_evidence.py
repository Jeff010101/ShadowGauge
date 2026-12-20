import unittest

from shadowgauge import cli_pairs, shadow_review


class WorkerComparisonTest(unittest.TestCase):
    def test_review_coverage_deduplicates_live_and_background_reviews(self):
        pair = {
            "source": "delegate",
            "opportunity": "t1",
            "started": True,
            "comparable": True,
            "a": {"status": "ok"},
            "b": {"status": "ok"},
        }
        live = dict(pair, handoff="review", parent_vote="tie", read_only=True)
        late = dict(pair, handoff="native", verdict="b")
        rows = [
            live,
            late,
            dict(live, verdict="a"),
            dict(live, parent_vote=None),
            dict(live, applied_before_choice=True),
            dict(live, b={"status": "invalid"}),
            dict(late, source="parent"),
            dict(late, source="replay"),
        ]
        stats = shadow_review.summary(rows, {"t1": 8})
        self.assertEqual(stats["observed"], 8)
        self.assertEqual(stats["live_decisions"], 2)
        self.assertEqual(stats["judged"], 2)
        self.assertEqual(stats["reviewed"], 3)
        self.assertEqual(stats["review_coverage"], 3 / 8)
        self.assertIsNone(shadow_review.summary([])["review_coverage"])

    def test_only_pair_complete_counters_and_keep_timing_independent(self):
        native = {"status": "ok", "host_total_tokens": 32}
        api = {"status": "ok", "input": 0, "output": 3}
        pair = {"source": "delegate", "parity": True, "comparable": True, "a": native, "b": api}
        rows = [
            dict(pair, lead_ms=-40),
            dict(pair, lead_ms=20, a=dict(native, usage_source="codex_turn", input=30, output=2)),
            dict(pair, lead_ms=30, b=dict(api, calls=2, usage_calls=1)),
            dict(pair, lead_ms=True, b=dict(api, calls=3)),
            dict(pair, b=dict(api, calls=2, usage_calls=2)),
            dict(pair, a={"status": "ok"}),
            dict(pair, b=dict(api, status="invalid")),
            dict(pair, comparable=False),
            dict(pair, source="parent"),
            dict(pair, source="passive"),
        ]
        stats = shadow_review.summary(rows)["worker_comparison"]
        self.assertEqual(stats["pairs"], 6)
        self.assertEqual(stats["tokens"]["host_total"], {"pairs": 2, "a": 64, "b": 6})
        self.assertEqual(stats["tokens"]["codex_turn"], {"pairs": 1, "a": 32, "b": 3})
        self.assertEqual(stats["missing_tokens"], 3)
        self.assertEqual((stats["api_first"], stats["timed"], stats["lead_ms_median"]), (2, 3, 20))

    def test_unmatched_deliveries_stay_out_of_usage_and_timing(self):
        pair = {
            "source": "delegate",
            "comparable": True,
            "lead_ms": 10,
            "a": {"status": "ok", "host_total_tokens": 32},
            "b": {"status": "ok", "input": 0, "output": 3},
        }
        rows = [pair, dict(pair, parity=False), dict(pair, parity=True, comparable=False)]
        summary = shadow_review.summary(rows)
        stats = summary["worker_comparison"]
        self.assertEqual((stats["pairs"], stats["timed"], stats["api_first"]), (0, 0, 0))
        self.assertEqual(stats["tokens"], {})
        self.assertIsNone(stats["lead_ms_median"])
        self.assertEqual(summary["comparable_pairs"], 2)

    def test_partial_worker_calls_cannot_create_a_complete_total(self):
        from unittest.mock import Mock

        from shadowgauge.shadow_agent import agent

        ask = Mock(
            side_effect=[
                {"status": "ok", "input": 9, "content": {"action": "read", "paths": ["a.py"]}},
                {"status": "ok", "output": 4, "content": {"action": "finish", "answer": "done"}},
            ]
        )
        info = agent(
            {"unified": True, "b": {"timeout": 5}}, "read", {"a.py": "x"}, 0, lambda: True, ask
        )
        self.assertEqual(info["status"], "ok")
        self.assertEqual((info["calls"], info["usage_calls"]), (2, 0))
        self.assertEqual((info["input"], info["output"]), (9, 4))
        self.assertIsNone(shadow_review.summary([{"b": info}])["by_arm"]["b"]["total_tokens"])


class ReviewLeadTest(unittest.TestCase):
    def record(self, **extra):
        r = {
            "kind": "fix",
            "stage": "reviewed",
            "handoff": "review",
            "b": {"status": "ok"},
            "cutoff": 100.0,
            "candidate_finished": 100.5,
            "review_ts": 102.0,
        }
        r.update(extra)
        return r

    def test_gap_between_submission_and_review(self):
        out = cli_pairs.observation(self.record())
        self.assertEqual(out["review_lead_ms"], 1500)
        self.assertEqual(shadow_review.handoffs([out])["ready_between"], 1)
        self.assertEqual(out["lead_ms"], -500)

    def test_late_completion(self):
        out = cli_pairs.observation(self.record(candidate_finished=103.0, handoff="native"))
        self.assertEqual(out["review_lead_ms"], -1000)
        self.assertEqual(out["lead_ms"], -3000)

    def test_paid_but_unavailable_is_not_a_successful_delivery(self):
        for way in ("native", "recover"):
            out = cli_pairs.observation(self.record(handoff=way))
            self.assertNotIn("review_lead_ms", out)
            self.assertEqual(out["lead_ms"], -500)

    def test_missing_review(self):
        out = cli_pairs.observation(self.record(review_ts=None))
        self.assertNotIn("review_lead_ms", out)
        self.assertEqual(out["lead_ms"], -500)

    def test_missing_finish(self):
        out = cli_pairs.observation(self.record(candidate_finished=None))
        self.assertNotIn("review_lead_ms", out)

    def test_failure(self):
        out = cli_pairs.observation(self.record(b={"status": "internal_error"}))
        self.assertNotIn("review_lead_ms", out)


class FunnelTest(unittest.TestCase):
    def setUp(self):
        self.nudges = [
            (1, "eligible", False, "t1"),
            (2, "eligible", False, "t1"),
            (3, "eligible", True, "t2"),
            (4, "eligible", False, "t3"),
            (5, "eligible", False, "t4"),
            (6, "skipped", False, "t5"),
        ]
        self.rows = [
            {"opportunity": "t1", "source": "delegate", "started": True},
            {"opportunity": "t1", "source": "delegate", "started": True},
            {"opportunity": "t1", "source": "parent", "started": True},
            {"opportunity": "t2", "source": "passive", "started": True},
            {"opportunity": "t3", "source": "parent", "started": True},
            {"opportunity": "t4", "source": "replay", "started": True},
            {"opportunity": "t4", "source": "delegate", "started": False},
            {"opportunity": "t9", "source": "delegate", "started": True},
            {"opportunity": "t5", "source": "delegate", "started": True},
        ]
        self.dispatches = {"t1": 1}

    def run_funnel(self):
        return shadow_review.funnel(self.rows, self.dispatches, self.nudges)

    def test_counts(self):
        out = self.run_funnel()
        self.assertEqual(out["eligible"], 4)
        self.assertEqual(out["launched"], 2)
        self.assertEqual(out["direct_only"], 1)
        self.assertEqual(out["unmeasured"], 1)

    def test_hook_skips_count_requests_without_overriding_launch_evidence(self):
        skips = {
            "t1": ["delegate_launch_failed"],
            "t3": ["edit_git_ignored"],
            "t4": ["edit_git_ignored", "edit_git_ignored", "delegate_not_enrolled"],
            "t5": ["edit_outside_checkout"],
        }
        out = shadow_review.funnel(self.rows, self.dispatches, self.nudges, skips=skips)
        self.assertEqual(out["reasons"], self.run_funnel()["reasons"])
        self.assertEqual(out["unmeasured_with_skips"], 1)
        self.assertEqual(
            out["skips_by_request"], {"edit_git_ignored": 1, "delegate_not_enrolled": 1}
        )

    def test_consistent(self):
        out = self.run_funnel()
        self.assertEqual(out["launched"] + out["direct_only"] + out["unmeasured"], out["eligible"])
        self.assertEqual(sum(out["reasons"].values()), out["unmeasured"])
        self.assertTrue(all(v >= 0 for v in out["reasons"].values()))

    def test_duplicates_do_not_inflate(self):
        before = self.run_funnel()
        self.nudges.append((7, "eligible", False, "t2"))
        self.rows.append({"opportunity": "t2", "source": "passive", "started": True})
        self.assertEqual(self.run_funnel(), before)

    def test_missing_dispatch_counts(self):
        with_counts = self.run_funnel()
        self.dispatches = {}
        self.assertEqual(self.run_funnel(), with_counts)

    def test_empty(self):
        out = shadow_review.funnel([], {}, [])
        self.assertEqual(out["eligible"], 0)
        self.assertEqual(out["unmeasured"], 0)
        self.assertEqual(sum(out["reasons"].values()), 0)


class SummaryTest(unittest.TestCase):
    def test_parallel_gaps_survive_partial_launch_and_direct_edits(self):
        rows = [
            {"source": "delegate", "opportunity": "a", "started": 5, "reason": "native_failed"},
            {"opportunity": "a", "stage": "skipped", "reason": "no_shared_snapshot"},
            {"opportunity": "a", "stage": "skipped", "reason": "budget"},
            {"source": "parent", "opportunity": "b", "started": 8},
            {"source": "replay", "opportunity": "a", "started": 9},
            {"source": "delegate", "opportunity": "c", "stage": "captured"},
            {"source": "passive", "opportunity": "d", "started": 4},
            {"source": "delegate", "opportunity": "d", "started": 6},
        ]
        out = shadow_review.summary(rows, {"a": 4, "b": 2, "c": 1, "d": 1})
        self.assertEqual((out["observed"], out["started"], out["unmatched"]), (9, 3, 3))
        gaps = out["launch_gaps"]
        self.assertEqual(gaps["partial_requests"], 1)
        self.assertEqual(gaps["missed_in_partial_requests"], 3)
        self.assertEqual(
            gaps["reasons"],
            {"untracked_dispatch": 3, "no_shared_snapshot": 1, "budget": 1, "captured": 1},
        )
        self.assertEqual(sum(gaps["reasons"].values()), out["observed"] - out["started"])

    def test_a_tracked_pending_delegation_is_not_an_untracked_dispatch(self):
        row = {"opportunity": "a", "source": "delegate", "stage": "captured"}
        req = shadow_review.funnel([row], {"a": 1}, [(0, "eligible", False, "a")])
        self.assertEqual(req["reasons"], {"captured": 1})
        self.assertEqual(shadow_review.summary([])["launch_gaps"]["reasons"], {})

    def test_observed_and_direct_separate(self):
        rows = [
            {"source": "delegate", "opportunity": "o1", "started": True},
            {"source": "delegate", "opportunity": "o1", "started": True},
            {"source": "parent", "opportunity": "o1", "started": True},
            {"source": "replay", "opportunity": "o2"},
        ]
        out = shadow_review.summary(rows, {"o1": 1, "o2": 3})
        self.assertEqual(out["observed"], 5)
        self.assertEqual(out["unmatched"], 3)
        self.assertEqual(out["started"], 2)
        self.assertEqual(out["parent"]["attempts"], 1)
        self.assertEqual(out["replay"]["attempts"], 1)
        self.assertEqual(out["handoff"]["delegated"], 2)
        self.assertAlmostEqual(out["coverage"], 2 / 5)

    def test_no_dispatches(self):
        out = shadow_review.summary([], None)
        self.assertEqual(out["observed"], 0)
        self.assertIsNone(out["coverage"])


def row(
    parent="p",
    a="na",
    b="cb",
    models=None,
    vote="a",
    quality="equal",
    acceptable="both",
    first="a",
    **extra,
):
    arm_b = {"model": b, "status": "ok"}
    if models is not None:
        arm_b["models"] = models
    out = {
        "parent_model": parent,
        "a": {"model": a, "status": "ok"},
        "b": arm_b,
        "parent_vote": vote,
        "quality": quality,
        "acceptable": acceptable,
        "presented_first": first,
    }
    out.update(extra)
    return out


def counts(**kw):
    return kw


class PreferenceTest(unittest.TestCase):
    def test_quality_counts_only_explicit_values(self):
        rows = [row(quality=q) for q in ("a", "b", "equal", None, "style")]
        result = shadow_review.preference(rows)
        self.assertEqual(result["quality_known"], 3)
        self.assertEqual(result["b_at_least_as_good"], 2)

    def test_groups_by_parent_model(self):
        rows = [
            row(parent="na", vote="a"),
            row(parent="cb", vote="b"),
            row(parent="dyn", models=["dyn"], vote="mix"),  # dynamic B route
            row(parent="w", a="w", b="w", vote="tie"),  # same worker
            row(parent="zz", vote="reject"),
            row(parent=None, vote=None),  # missing parent
            row(parent="na", a=None),  # missing arm model
        ]
        by_model = shadow_review.preference(rows)["by_model"]
        self.assertEqual(
            set(by_model), {"native_only", "candidate_only", "both", "neither", "unknown"}
        )
        self.assertEqual(by_model["native_only"], counts(a=1))
        self.assertEqual(by_model["candidate_only"], counts(b=1, mix=1))
        self.assertEqual(by_model["both"], counts(tie=1))
        self.assertEqual(by_model["neither"], counts(reject=1))
        self.assertEqual(by_model["unknown"], counts(a=1, unknown=1))

    def test_reviewer_change_uses_review_model(self):
        rows = [row(parent="na", review_model="cb", vote="b")]
        by_model = shadow_review.preference(rows)["by_model"]
        self.assertEqual(by_model["candidate_only"], counts(b=1))
        self.assertEqual(by_model["native_only"], counts())

    def test_only_both_acceptable_and_equal_rows_count(self):
        rows = [row(), row(quality="a"), row(acceptable="a"), row(quality="b", acceptable=None)]
        result = shadow_review.preference(rows)
        self.assertEqual(result["by_model"]["neither"], counts(a=1))
        self.assertEqual(result["quality_known"], 4)

    def test_by_first(self):
        rows = [row(first="a", vote="a"), row(first="b", vote="b"), row(first=None, vote="style")]
        by_first = shadow_review.preference(rows)["by_first"]
        self.assertEqual(
            by_first, {"a": counts(a=1), "b": counts(b=1), "unknown": counts(unknown=1)}
        )


class ReviewerTest(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        self.ask = self.enterContext(patch("shadowgauge.provider.timed_request"))
        self.ask.return_value = {
            "status": "ok",
            "model": "independent",
            "content": "tie",
            "input": 100,
            "output": 2,
        }
        self.worker = {"url": "https://candidate.example/v1/chat/completions", "model": "b"}
        self.reviewer = dict(self.worker, model="reviewer")
        self.cfg = {"b": self.worker, "judge": self.reviewer}
        self.review = row(
            "parent",
            review_model="parent",
            first="b",
            parity=True,
            source="delegate",
            handoff="review",
            stage="offered",
        )

    def run_judge(self, active=True):
        proposal = {"answer": "sensitive test text", "files": {}}
        shadow_review.judge_pair(
            self.cfg, self.review, "task", {}, proposal, proposal, lambda: active
        )

    def test_live_opt_in_only_and_anonymous(self):
        self.cfg.pop("judge")
        self.run_judge()
        self.ask.assert_not_called()
        self.cfg["judge"] = self.reviewer
        self.run_judge(active=False)
        self.ask.assert_not_called()
        self.run_judge()
        service, payload = self.ask.call_args.args
        self.assertIs(service, self.reviewer)
        self.assertNotIn("parent", payload["prompt"])
        self.assertNotIn("sensitive test text", str(self.review))
        self.assertEqual(self.review["stage"], "offered")
        self.assertEqual(self.review["parent_vote"], "a")
        self.assertEqual(self.review["audit_source"], "same_endpoint")
        self.assertEqual(self.review["audit_verdict"], "tie")
        self.assertNotIn("verdict", self.review)
        stats = shadow_review.handoffs([self.review])["audits"]
        self.assertEqual((stats["compared"], stats["agreed"], stats["tokens"]), (1, 1, 102))
        del self.review["review_model"]
        self.assertEqual(shadow_review.audits([self.review])["compared"], 0)
        self.review["review_model"] = "independent"
        self.assertEqual(shadow_review.audits([self.review])["compared"], 0)
        self.review["review_model"] = "parent"
        self.review["b"]["models"] = ["independent", "other"]
        self.assertEqual(shadow_review.audits([self.review])["compared"], 0)

    def test_pre_applied_audit_counts_usage_only(self):
        self.run_judge()
        self.review["applied_before_choice"] = True
        after = shadow_review.handoffs([self.review])
        audit = after["audits"]
        self.assertEqual(audit["usage"], {"tokens": 102, "with_usage": 1, "calls": 1})
        self.assertEqual((audit["attempted"], audit["compared"], audit["agreed"]), (0, 0, 0))
        self.assertEqual(after["ratings"]["all"]["reviews"], 0)
        self.assertEqual(after["adopted"], {"a": 0, "b": 0})
        from shadowgauge.report import _evidence

        self.assertIn("Reported review tokens 102 (1/1 calls)", _evidence(after))

    def test_audit_failure_keeps_live_outcome(self):
        self.reviewer["url"] = "https://judge.example/v1/chat/completions"
        self.ask.side_effect = OSError("no raw details")
        self.run_judge()
        self.assertEqual(self.review["audit_source"], "other_endpoint")
        self.assertEqual(self.review["audit_status"], "error")
        self.assertEqual(self.review["quality"], "equal")
        self.assertNotIn("no raw details", str(self.review))
        self.ask.assert_called_once()

    def test_late_primary_review_never_scores_a_fallback_as_a_choice(self):
        self.review = {
            "source": "delegate",
            "handoff": "native",
            "parity": True,
            "verified": True,
            "selected": "a",
        }
        self.run_judge()
        self.assertEqual(self.review["judge_status"], "ok")
        self.assertEqual(self.review["verdict"], "tie")
        self.assertNotIn("audit_verdict", self.review)
        self.assertEqual(self.ask.call_args.args[0], self.reviewer)
        self.assertEqual(shadow_review.handoffs([self.review])["adopted"], {"a": 0, "b": 0})
        del self.cfg["judge"]
        self.run_judge()
        self.assertEqual(self.ask.call_args.args[0], self.worker)

    def test_conflicts_keep_ratings_and_execution_evidence_separate(self):
        self.review["tests"] = {"a": "pass/pass", "b": "fail/pass"}
        self.assertEqual(shadow_review.handoffs([self.review])["test_conflicts"], {"b": 1})
        self.review["acceptable"] = "a"
        self.assertEqual(shadow_review.test_conflicts(self.review), [])
        self.review["tests"]["a"] = "syntax_only"
        self.assertEqual(shadow_review.test_conflicts(self.review), [])

    def test_editor_paths(self):
        from pathlib import Path

        from shadowgauge.handoff import edit_paths

        root = Path.cwd()

        def paths(tool, **args):
            return edit_paths({"toolName": tool, "toolArgs": args}, root)

        self.assertEqual(
            paths(
                "apply_patch",
                input="*** Begin Patch\n*** Update File: a.py\n@@\n+x\n*** Add File: b\n+x\n*** End Patch",
            ),
            ["a.py", "b"],
        )
        self.assertEqual(paths("str_replace_editor", command="view", path="a.py"), [])
        self.assertEqual(
            paths(
                "multi_replace_string_in_file",
                replacements=[
                    {"filePath": str(root / "a.py")},
                    {"filePath": "a.py"},
                    {"filePath": "b"},
                ],
            ),
            ["a.py", "b"],
        )
        self.assertEqual(paths("replace_string_in_file", filePath="../private"), [])
        self.assertEqual(paths("powershell", path="file.py"), [])
