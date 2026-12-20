"""Coverage for the session and API boundaries not visible in M1 metrics."""

import json
import tempfile
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from shadowgauge import pilot_store
from shadowgauge.core import digest
from shadowgauge.demo import config, fixture
from shadowgauge.integrations import install, load, session_start
from shadowgauge.pilot import Worker, delegate
from shadowgauge.protocol import handle
from shadowgauge.provider import parse_work


class FormatTests(unittest.TestCase):
    def test_literal_blocks(self):
        raw = r"""<<<SUMMARY>>>
two files
<<<EDIT a.py>>>
path = "c:\\bad"
<<<REPLACE>>>
path = "c:\\new"
<<<END>>>
<<<EDIT test.py>>>
<<<REPLACE>>>
assert True

<<<END>>>
<<<DONE>>>"""
        result = parse_work(raw.replace("\n", "\r\n"))
        self.assertEqual(parse_work("Here is my proposal.\n\n" + raw), result)
        with self.assertRaises(ValueError):
            parse_work(raw + "\n" + raw)
        self.assertEqual(
            result["edits"],
            [
                {
                    "path": "a.py",
                    "before": r'path = "c:\\bad"',
                    "after": r'path = "c:\\new"',
                },
                {"path": "test.py", "before": "", "after": "assert True\n"},
            ],
        )
        self.assertEqual(parse_work("<<<SUMMARY>>>\nhello\n<<<DONE>>>")["edits"], [])
        for s in (
            raw[:-2],
            raw.replace("<<<REPLACE>>>", ""),
            raw.replace("<<<END>>>", ""),
            raw + "\nextra",
        ):
            with self.assertRaises(ValueError):
                parse_work(s)


class PilotEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "src"
        self.root.mkdir()
        self.file = self.root / "a.py"
        self.file.write_text("return 1\n")
        self.folder = base / "data"
        self.cfg = dict(
            config(self.root, self.api),
            client="vscode",
            pilot="hybrid",
            strategy="execute",
            allow=["*.py"],
            limit=3,
        )
        install(self.folder, Path("sg.py"), self.cfg, True)
        self.cfg = load(self.folder)
        self.cap = pilot_store.assign(self.folder, self.cfg, "trial", "test", None)
        self.worker = Worker(self.folder)
        self.api.script.requests.clear()
        self.api.script.responses = {
            "ok": {
                "summary": "ok",
                "edits": [{"path": "a.py", "before": "1", "after": "2"}],
            }
        }

    def call(self, task="implement a.py"):
        return handle(
            self.worker,
            {
                "method": "tools/call",
                "params": {
                    "name": "sg_work",
                    "arguments": {
                        "ticket": self.cap,
                        "kind": "implement",
                        "task": task,
                        "paths": ["a.py"],
                        "targets": ["a.py"],
                    },
                },
            },
        )

    def run_delegate(self, job, seconds=5):
        files = {"a.py": "return 1\n"}
        with (
            patch("shadowgauge.pilot.start_request", return_value=job) as start,
        ):
            result = delegate(
                self.folder,
                self.cfg,
                self.cap,
                "implement",
                "implement a.py",
                files,
                ["a.py"],
                time.monotonic() + seconds,
            )
        return result, pilot_store.rows(self.folder)[0]["calls"][0], start

    def test_only_rejected_edits_retain_the_request_trace(self):
        for before, expected in (("1", "proposed"), ("not in file", "invalid_anchors")):
            with self.subTest(status=expected):
                reply = {
                    "summary": "ok",
                    "edits": [{"path": "a.py", "before": before, "after": "2"}],
                }
                trace = "req_" + "a" * 32
                with patch(
                    "shadowgauge.core.timed_request",
                    return_value={
                        "status": "ok",
                        "content": reply,
                        "request_id": trace,
                        "request_time": "2026-01-01T00:00:00Z",
                    },
                ):
                    self.call("implement a.py " + expected)
                stats = pilot_store.rows(self.folder)[0]["calls"][-1]
                self.assertEqual(stats["status"], expected)
                self.assertEqual(
                    stats.get("request_id"), trace if expected == "invalid_anchors" else None
                )
                self.assertEqual("request_time" in stats, expected == "invalid_anchors")

    def test_late_completed_response_keeps_usage_not_proposal(self):
        job = Future()
        job.set_result(
            {
                "status": "ok",
                "ms": 9999999,
                "input": 11,
                "output": 7,
                "model": "m",
                "estimated_usd": 0.5,
                "content": self.api.script.responses["ok"],
            }
        )
        result, stats, _ = self.run_delegate(job)
        self.assertEqual(result["status"], "deadline")
        self.assertNotIn("edits", result)
        self.assertEqual(
            {k: stats[k] for k in ("input", "output", "model", "estimated_usd")},
            {"input": 11, "output": 7, "model": "m", "estimated_usd": 0.5},
        )
        self.assertTrue(stats["dispatched"])

    def test_pending_after_deadline_has_no_usage(self):
        job = Future()
        with patch.object(job, "result", side_effect=TimeoutError):
            result, stats, _ = self.run_delegate(job)
        self.assertEqual((result["status"], stats["status"]), ("deadline", "deadline"))
        self.assertTrue(stats["dispatched"])
        self.assertFalse(job.done())
        self.assertFalse({"input", "output", "model", "estimated_usd"} & stats.keys())

    def test_pause_after_reserve_skips_dispatch(self):
        real = pilot_store.reserve

        def reserve_then_pause(*args, **kwargs):
            ref = real(*args, **kwargs)
            (self.folder / "paused").touch()
            return ref

        with patch.object(pilot_store, "reserve", side_effect=reserve_then_pause):
            result, stats, start = self.run_delegate(Future())
        self.assertEqual(result["status"], "paused")
        self.assertIs(stats["dispatched"], False)
        start.assert_not_called()
        self.assertEqual(self.api.script.requests, [])

    def test_followup_and_session_optout(self):
        tools = handle(self.worker, {"method": "tools/list"})["tools"]
        self.assertEqual({t["name"] for t in tools}, {"sg_work", "sg_verify"})
        r = self.call()
        self.assertEqual(json.loads(r["content"][0]["text"])["status"], "proposed")
        self.assertTrue(self.call().get("isError"))
        session_start(
            self.folder,
            {"sessionId": "trial", "cwd": str(self.root), "prompt": "不要外发"},
            True,
        )
        self.assertTrue(self.call("implement second task").get("isError"))
        self.assertEqual(len(self.api.script.requests), 1)

    def test_pause_live_server(self):
        (self.folder / "paused").touch()
        self.assertTrue(self.call().get("isError"))
        self.assertEqual(len(self.api.script.requests), 0)

    def test_missing_key_and_timeout_remain_in_hybrid(self):
        event = {
            "source": "new",
            "sessionId": "missing",
            "initialPrompt": "Fix a.py",
            "cwd": str(self.root),
        }
        with patch("shadowgauge.pilot.api_key", return_value=None):
            self.assertFalse(session_start(self.folder, event))
        with (
            patch("shadowgauge.pilot.shortlist", return_value={"a.py": "return 1\n"}),
            patch("shadowgauge.core.timed_request", return_value={"status": "timeout", "ms": 100}),
        ):
            self.assertFalse(session_start(self.folder, dict(event, sessionId="timeout")))
        results = [r for r in pilot_store.rows(self.folder) if r["status"] != "starting"]
        self.assertEqual({r["status"] for r in results}, {"missing_key", "timeout"})
        self.assertEqual({r["arm"] for r in results}, {"hybrid"})
        self.assertEqual(len(self.api.script.requests), 0)

    def test_failed_ledger_does_not_start_request(self):
        import sqlite3

        with patch("shadowgauge.pilot_store.ledger", side_effect=sqlite3.OperationalError()):
            self.assertTrue(self.call().get("isError"))
        self.assertEqual(self.api.script.requests, [])

    def test_local_wait_limit_is_not_a_transport_timeout(self):
        from concurrent.futures import Future

        future = Future()
        future.set_result({"status": "ok", "ms": 9999999})
        with patch("shadowgauge.pilot.start_request", return_value=future):
            self.assertIn("deadline", self.call()["content"][0]["text"])
        [call] = pilot_store.rows(self.folder)[0]["calls"]
        self.assertEqual(call["status"], "deadline")
        self.assertGreater(call["started"], 0)

    def test_failure_and_race(self):
        with patch(
            "shadowgauge.core.timed_request",
            return_value={"status": "http_429", "ms": 25},
        ):
            self.assertIn("http_429", self.call()["content"][0]["text"])

        def change(*args):
            self.file.write_text("return 3\n")
            return {"status": "ok", "content": self.api.script.responses["ok"]}

        with patch("shadowgauge.core.timed_request", side_effect=change):
            self.assertIn("stale", self.call("fix a.py")["content"][0]["text"])
        self.assertEqual(
            [c["status"] for c in pilot_store.rows(self.folder)[0]["calls"]],
            ["http_429", "stale"],
        )

    def test_readback_requires_session_and_complete_edit(self):
        self.call()
        key = digest("trial")
        self.file.write_text("return 2\n")
        pilot_store.check_delivered(self.folder, self.cfg, {"other": {str(self.file)}})
        self.assertNotIn("matched_disk", pilot_store.rows(self.folder)[0]["calls"][0])
        pilot_store.check_delivered(self.folder, self.cfg, {key: {str(self.file)}})
        self.assertTrue(pilot_store.rows(self.folder)[0]["calls"][0]["matched_disk"])

    def test_sync_no_hook_quality_and_dedup(self):
        state = self.root.parent / "state"
        self.cfg["since"] = 0
        for sid in ("trial", "missed"):
            folder = state / sid
            folder.mkdir(parents=True)
            events = [
                (
                    "session.start",
                    {"sessionId": sid, "context": {"cwd": str(self.root)}},
                ),
                ("user.message", {"content": "hidden query"}),
                ("assistant.turn_start", {}),
                (
                    "tool.execution_start",
                    {
                        "toolCallId": "run",
                        "toolName": "powershell",
                        "arguments": {"command": "python -m unittest"},
                    },
                ),
                (
                    "tool.execution_complete",
                    {
                        "toolCallId": "run",
                        "toolTelemetry": {"metrics": {"exit_code": 1}},
                    },
                ),
                ("assistant.turn_end", {}),
                ("session.shutdown", {"totalNanoAiu": 1}),
            ]
            (folder / "events.jsonl").write_text(
                "\n".join(
                    json.dumps({"timestamp": "2026-10-10T12:00:00Z", "type": typ, "data": data})
                    for typ, data in events
                )
            )
        for _ in range(2):
            self.assertEqual(pilot_store.sync(self.folder, self.cfg, state), 2)
        pilot_store.feedback(self.folder, digest("trial")[:10], "pass")
        pilot_store.feedback(self.folder, digest("trial")[:10], "fail", "generated")
        pilot_store.feedback(self.folder, digest("trial")[:10], "pass", "independent")
        rows = pilot_store.rows(self.folder)
        trial = next(r for r in rows if r["session"] == digest("trial"))
        self.assertEqual((trial["independent"], trial["generated"]), ("pass", "fail"))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["status"] for r in rows}, {"starting", "no_hook"})
        self.assertEqual({r["quality"] for r in rows}, {"pass", "unknown"})
        self.assertTrue(all(r["checks"] == ["fail"] for r in rows))
        self.assertNotIn("hidden query", json.dumps(rows))
