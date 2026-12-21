import csv
import datetime as dt
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from shadowgauge import continuous, provider, report, shadow_agent, shadow_review
from shadowgauge.core import Store, digest
from shadowgauge.reliability import collect_host, diagnose, executions, summarize
from shadowgauge.shadow_trace import NativeTrace

ERROR = (
    "retried 5 times (total retry wait time: 14.31 seconds) Last error: "
    '502 Request Failed: 400 {"error":{"message":"top_p is deprecated for this model. PRIVATE"}}'
)


class Diagnostics(unittest.TestCase):
    def test_message_config_rejection_keeps_only_field_path(self):
        for item in ("messages.0", "messages[12]"):
            self.assertEqual(
                diagnose(f"{item}.output_config: Extra inputs are not permitted PRIVATE", 400),
                {
                    "reason": "unsupported_parameter",
                    "parameter": "messages[].output_config",
                    "http": 400,
                },
            )
        self.assertEqual(
            diagnose("output_config: invalid effort", 400)["reason"], "invalid_request"
        )

    def test_http_chain_and_missing_observations(self):
        self.assertEqual(
            diagnose(ERROR, host=True),
            {
                "outer_http": 502,
                "http": 400,
                "parameter": "top_p",
                "reason": "deprecated_parameter",
                "retries": 5,
                "retry_wait_ms": 14310,
            },
        )
        self.assertEqual(
            diagnose("unknown_parameter messages[].cot_id", 400),
            {"reason": "unknown_parameter", "parameter": "cot_id", "http": 400},
        )
        for status, reason in [
            (429, "rate_limit"),
            (502, "upstream"),
            (401, "authentication"),
            (504, "timeout"),
            (413, "request_too_large"),
        ]:
            self.assertEqual(
                diagnose("PRIVATE", status, host=True), {"reason": reason, "http": status}
            )
        self.assertEqual(diagnose("unknown_parameter: PRIVATE"), {"reason": "unknown_parameter"})
        self.assertEqual(diagnose(None), {"reason": "unknown"})
        self.assertNotIn("retries", diagnose(ERROR))

    def test_unsupported_model_is_distinct_from_parameter_rejection(self):
        self.assertEqual(diagnose("model_not_supported"), {"reason": "unsupported_model"})
        self.assertEqual(
            diagnose("unsupported_model: this model cannot be used with tools", 400),
            {"reason": "unsupported_model", "http": 400},
        )
        self.assertEqual(diagnose("unsupported_model", 429)["reason"], "rate_limit")
        self.assertEqual(
            diagnose("top_p is not supported for this model", 400),
            {"reason": "unsupported_parameter", "parameter": "top_p", "http": 400},
        )
        self.assertEqual(diagnose("unsupported_model_option", 400)["reason"], "invalid_request")

    def test_provider_discards_body_and_preserves_http_on_broken_read(self):
        service = {"model": "route", "url": "https://example.org/chat/completions", "timeout": 12}
        with (
            patch.object(provider, "api_key", return_value="SECRET"),
            patch.object(provider.http.client, "HTTPSConnection") as factory,
        ):
            response = factory.return_value.getresponse.return_value
            response.status = 400
            response.read1.side_effect = [
                b"unsupported_parameter: temperature PRIVATE",
                TimeoutError(),
            ]
            first = provider.timed_request(service, {"mode": "answer"})
            second = provider.timed_request(service, {"mode": "answer"})
            self.assertEqual(first["failure"]["reason"], "unsupported_parameter")
            self.assertEqual(first["failure"]["parameter"], "temperature")
            self.assertEqual(second["status"], "http_400")
            self.assertEqual(second["failure"]["reason"], "invalid_request")
            response.read1.assert_called_with(8192)
            self.assertNotIn("PRIVATE", json.dumps([first, second]))
            self.assertEqual(factory.return_value.request.call_count, 2)

    def test_failed_and_interrupted_counters_are_separate_from_success(self):
        rows = executions(
            [],
            [
                {
                    "ts": 1_700_000_001,
                    "a": {"status": "ok", "host_total_tokens": 999},
                    "b": {
                        "status": "invalid_action",
                        "anchor_error": "ambiguous_anchor",
                        "repeated_action": "finish",
                        "calls": 2,
                        "usage_calls": 2,
                        "input": 10,
                        "output": 5,
                    },
                    "judge_status": "invalid",
                    "judge_calls": 2,
                    "judge_usage_calls": 1,
                    "judge_known_tokens": 7,
                },
                {
                    "ts": 1_700_000_002,
                    "b": {
                        "status": "invalid",
                        "calls": 2,
                        "usage_calls": 1,
                        "input": 11,
                        "output": 12,
                    },
                },
                {"ts": 1_700_000_003, "b": {"status": "timeout", "input": 0, "output": 0}},
                {"ts": 1_700_000_004, "b": {"status": "cancelled", "input": 2, "output": True}},
            ],
        )
        stats = summarize(rows)
        self.assertEqual(stats["native"]["non_success_tokens"], {})
        self.assertEqual(
            stats["candidate"]["non_success_tokens"],
            {"input_output": {"attempts": 2, "tokens": 15}},
        )
        self.assertEqual(
            stats["judge"]["non_success_tokens"], {"review_calls": {"attempts": 1, "tokens": 7}}
        )
        with tempfile.TemporaryDirectory() as td:
            page = report.reliability_section(rows, Path(td))
            self.assertIn("Observed tokens", page)
            self.assertIn("2/4", page)
            with (Path(td) / "reliability.csv").open(encoding="utf-8-sig", newline="") as f:
                data = {
                    row["status"]: row for row in csv.DictReader(f) if row["actor"] == "candidate"
                }
            self.assertEqual(data["timeout"]["observed_tokens"], "0")
            self.assertEqual(data["invalid_action"]["observed_tokens"], "15")
            self.assertEqual(data["invalid_action"]["token_source"], "input_output")
            self.assertEqual(data["invalid_action"]["anchor_error"], "ambiguous_anchor")
            self.assertEqual(data["invalid_action"]["repeated_action"], "finish")
            self.assertEqual(data["invalid"]["observed_tokens"], "")
            self.assertEqual(data["cancelled"]["observed_tokens"], "")

    def test_recovered_judge_and_agent_steps_do_not_inflate_retries(self):
        ask = Mock(
            side_effect=[
                {"status": "ok", "content": "PRIVATE", "ms": 12},
                {"status": "ok", "content": "tie", "ms": 25},
            ]
        )
        result = shadow_review.blind("job", {}, {}, {}, ask)
        rows = [{"ts": 1, "a": {"status": "ok"}, "b": {"status": "ok", "calls": 4}, **result}]
        stats = summarize(executions([], rows))
        self.assertEqual(stats["candidate"]["retries"], 0)
        self.assertIsNone(stats["native"]["retries"])
        self.assertEqual(stats["judge"]["retries"], 1)
        self.assertEqual(stats["judge"]["retry_ms"], 25)
        self.assertEqual(stats["judge"]["retry_reasons"], {"unparsed": 1})
        self.assertEqual(stats["judge"]["failures"], 0)
        self.assertEqual(shadow_review.summary(rows)["verdicts"]["tie"], 1)
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_failed_attempt_ids_reach_local_export_without_conflating_retries(self):
        first = {"status": "invalid", "request_id": "ref_" + "a" * 24, "request_time": "t1"}
        last = {"status": "http_500", "request_id": "ref_" + "b" * 24, "request_time": "t2"}
        ok = {"status": "ok", "content": "tie"}
        candidate = shadow_agent.agent(
            {"b": {"timeout": 4, "model": "mix"}},
            "task",
            {},
            time.time(),
            lambda: True,
            Mock(return_value=last),
        )
        verdict = shadow_review.blind("job", {}, {}, {}, Mock(side_effect=[first, ok]))
        failed = shadow_review.blind("job", {}, {}, {}, Mock(side_effect=[first, last]))
        self.assertEqual(failed["judge_request_id"], last["request_id"])
        rows = executions([], [{"ts": time.time(), "b": candidate, **verdict}])
        with tempfile.TemporaryDirectory() as tmp:
            report.reliability_section(rows, Path(tmp))
            with (Path(tmp) / "reliability.csv").open(encoding="utf-8-sig", newline="") as f:
                data = {r["actor"]: r for r in csv.DictReader(f)}
        self.assertEqual(data["candidate"]["request_id"], last["request_id"])
        self.assertEqual(data["candidate"]["request_time"], "t2")
        self.assertEqual(data["judge"]["retry_of_id"], first["request_id"])
        self.assertEqual(data["judge"]["retry_of_time"], "t1")
        self.assertFalse(data["judge"]["request_id"])
        self.assertEqual(data["judge"]["group"], "success")

    def test_candidate_api_failure_is_not_a_vote(self):
        ask = Mock(return_value={"status": "http_400", "failure": diagnose(ERROR, 502), "ms": 35})
        candidate = shadow_agent.agent(
            {"b": {"timeout": 4, "model": "mix"}}, "task", {}, time.time(), lambda: True, ask
        )
        row = {"ts": 1, "a": {"status": "ok"}, "b": candidate, "started": True}
        observed = executions([], [row, dict(row, source="replay"), dict(row, fixture=True)])
        self.assertEqual(len(observed), 2)
        self.assertEqual(summarize(observed)["candidate"]["compatibility"], 1)
        self.assertEqual(summarize(observed)["candidate"]["parameters"], {"top_p": 1})
        self.assertEqual(candidate["route"], "mix")
        self.assertEqual(shadow_review.summary([row])["judged"], 0)
        ask.assert_called_once()

    def test_failed_time_coverage_keeps_zero_missing_and_interrupted_apart(self):
        def stats(*arms):
            rows = [{"ts": i, "b": arm} for i, arm in enumerate(arms)]
            return summarize(executions([], rows))["candidate"]

        stopped = {"status": "cancelled", "ms": 900}
        partial = stats({"status": "http_500", "ms": 120}, {"status": "http_500"}, stopped)
        self.assertEqual((partial["failures"], partial["interrupted"]), (2, 1))
        self.assertEqual((partial["failed_ms"], partial["failed_ms_known"]), (120, 1))
        for bad in (-5, True, "3", 1.5):
            invalid = stats({"status": "http_500", "ms": bad})
            self.assertEqual((invalid["failed_ms"], invalid["failed_ms_known"]), (None, 0))
        unknown = stats({"status": "http_500"}, {"status": "http_500", "ms": None}, stopped)
        self.assertIsNone(unknown["failed_ms"])
        self.assertEqual((unknown["failures"], unknown["failed_ms_known"]), (2, 0))
        zero = stats({"status": "http_500", "ms": 0}, {"status": "http_500"}, stopped)
        self.assertEqual((zero["failed_ms"], zero["failed_ms_known"]), (0, 1))
        rows = executions([], [{"ts": time.time(), "b": {"status": "http_500", "ms": 0}}])
        with tempfile.TemporaryDirectory() as tmp:
            page = report.reliability_section(rows, Path(tmp))
        self.assertIn("Failures with duration", page)
        self.assertIn("<td>1/1</td>", page)

    def test_native_events_and_cancelled_execution(self):
        trace = NativeTrace(".", {})
        trace.feed("session.error", {"message": ERROR, "statusCode": 502})
        trace.feed("subagent.failed", {"error": "PRIVATE", "durationMs": 45000})
        row = {"ts": 1, "a": {"status": "failed", **trace.metrics}, "b": {"status": "cancelled"}}
        stats = summarize(executions([], [row]))
        self.assertEqual(stats["native"]["failed_ms"], 45000)
        self.assertEqual(stats["native"]["retry_wait_ms"], 14310)
        self.assertEqual(stats["candidate"]["failures"], 0)
        self.assertEqual(stats["candidate"]["interrupted"], 1)
        self.assertNotIn("PRIVATE", json.dumps(trace.metrics))


class HostEvidence(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.root = self.home / "project"
        self.root.mkdir()
        self.store = Store(self.home / "profile")
        self.path = self.home / ".copilot/session-state/chat/events.jsonl"
        self.path.parent.mkdir(parents=True)
        self.session = digest("chat")
        self.ts = time.time() - 60
        with self.store.db() as db:
            continuous._init(db)
            db.execute("INSERT INTO nudges VALUES('tag',?,'eligible',0)", (self.ts,))
            db.execute("INSERT INTO pair_sessions VALUES(?,'test','tag',NULL,0)", (self.session,))
        self.add(-2, "session.start", sessionId="chat", context={"cwd": str(self.root)})
        self.add(-1, "session.model_change", newModel="parent")
        self.add(-1, "session.error", message="outside window")
        self.add(1, "session.model_change", "child", newModel="child")
        self.add(2, "session.error", "child", message=ERROR, statusCode=502)
        self.add(
            2,
            "subagent.failed",
            "child",
            toolCallId="call",
            model="worker",
            error=ERROR,
            durationMs=42000,
        )
        self.add(
            3,
            "session.error",
            message="unknown_parameter messages[].cot_id PRIVATE",
            statusCode=400,
        )

    def add(self, offset, kind, child=None, **data):
        stamp = dt.datetime.fromtimestamp(self.ts + offset, dt.timezone.utc).isoformat()
        with self.path.open("a", encoding="utf8") as f:
            print(
                json.dumps({"timestamp": stamp, "type": kind, "data": data, "agentId": child}),
                file=f,
            )

    def test_model_rejection_keeps_host_actor_without_provider_attribution(self):
        message = (
            "Execution failed: 400 The requested model is not supported. (Request ID: PRIVATE)"
        )
        self.add(4, "session.error", message=message)
        host = collect_host(self.store, self.root, 0)
        rows = executions([], [], host)
        (row,) = [r for r in rows if r["reason"] == "unsupported_model"]
        self.assertEqual(
            (row["actor"], row["group"], row["http"]), ("host_parent", "compatibility", 400)
        )
        self.assertIsNone(row["parameter"])
        self.assertNotIn("PRIVATE", json.dumps(host))

    def test_recoverable_model_events_are_neither_failures_nor_retry_counts(self):
        base = collect_host(self.store, self.root, 0)

        def hook(offset, key, context="model_call", recoverable=True, child=None):
            self.add(
                offset,
                "hook.start",
                child,
                hookType="errorOccurred",
                hookInvocationId=key,
                input={
                    "errorContext": context,
                    "recoverable": recoverable,
                    "error": {
                        "message": "PRIVATE connection forcibly closed (os error 10054)",
                        "stack": "PRIVATE",
                    },
                },
            )

        hook(-1, "early")
        hook(4, "same")
        hook(5, "same")
        hook(6, "tool", context="tool_execution")
        hook(7, "fatal", recoverable=False)
        hook(8, "nested", child="worker")
        host = collect_host(self.store, self.root, 0)
        self.assertEqual(len(host) - len(base), 2)
        self.assertEqual(collect_host(self.store, self.root, 0), host)
        rows = executions([], [], host)
        notices = [r for r in rows if r["group"] == "recoverable"]
        self.assertEqual({r["actor"] for r in notices}, {"host_parent", "host_worker"})
        self.assertTrue(all(r["retries"] is None for r in notices))
        after, before = summarize(rows), summarize(executions([], [], base))
        for actor in ("host_parent", "host_worker"):
            for key in ("failures", "retries", "reasons", "failed_ms"):
                self.assertEqual(after[actor][key], before[actor][key])
            self.assertEqual(after[actor]["recoverable_reasons"], {"connection_reset": 1})
        html = report.reliability_section(rows, self.home)
        self.assertIn("Recoverable events", html)
        self.assertNotIn("PRIVATE", json.dumps([host, rows, html]))
        self.assertNotIn("os error", (self.home / "reliability.csv").read_text("utf-8-sig"))

        # If the host later gives up, count the terminal retry report just once.
        self.add(9, "session.error", message=ERROR, statusCode=502)
        final = collect_host(self.store, self.root, 0)
        self.assertEqual(collect_host(self.store, self.root, 0), final)
        latest = summarize(executions([], [], final))["host_parent"]
        self.assertEqual(latest["recoverable"], 1)
        self.assertEqual(latest["failures"], after["host_parent"]["failures"] + 1)
        self.assertEqual(latest["retries"], 5)

    def test_import_once_even_when_paired_and_logs_rotate(self):
        self.assertEqual(collect_host(self.store, self.home, 0), {})
        host = collect_host(self.store, self.root, 0)
        self.assertEqual(len(host), 2)
        self.assertEqual(host, collect_host(self.store, self.root, 0))
        self.path.unlink()
        self.assertEqual(host, collect_host(self.store, self.root, 0))
        rows = executions(
            [],
            [{"ts": self.ts, "id": digest(self.session + "\0call"), "a": {"status": "failed"}}],
            host,
        )
        self.assertEqual(len(rows), 2)
        stats = summarize(rows)
        self.assertEqual(stats["native"]["retries"], 5)
        self.assertEqual(stats["host_parent"]["parameters"], {"cot_id": 1})
        self.assertIsNone(stats["host_parent"]["successes"])
        self.assertEqual(rows[0]["route"], "parent")
        self.assertNotIn("PRIVATE", json.dumps(host))
        self.assertEqual(collect_host(self.store, self.root, self.ts + 4), {})

    def test_eligible_window_closes_before_opt_out_and_exports(self):
        cfg = {"root": str(self.root), "unified": True, "client": "vscode"}
        continuous.on_event(
            self.store.folder,
            cfg,
            {"sessionId": "chat", "prompt": "local only, private"},
            True,
            False,
        )
        with self.store.db() as db:
            self.assertIsNone(db.execute("SELECT turn FROM pair_sessions").fetchone()[0])
        self.add(100, "session.error", message="after opt out", statusCode=401)
        page = report.generate(self.store, paired_root=self.root, unified=True)
        self.assertIn("API compatibility and execution reliability", page.read_text("utf8"))
        with (page.parent / "reliability.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual({x["parameter"] for x in rows}, {"top_p", "cot_id"})
        self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertEqual(len(collect_host(self.store, self.root, 0)), 2)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM host_windows").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
