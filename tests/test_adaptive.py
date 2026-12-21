"""Adaptive dispatch against a real loopback endpoint and synthetic Copilot events."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from shadowgauge import pilot_store as store
from shadowgauge.adaptive import after_tool
from shadowgauge.demo import Fixture, config, fixture
from shadowgauge.integrations import install, load, session_start
from shadowgauge.intent import category
from shadowgauge.offload import Evidence, offload
from shadowgauge.pilot_report import make_report

PROMPT = "在 calc.py 增加 calculate，并在 tests/test_calc.py 补回归测试，支持生成器，不修改原数据。"
SID = "local-test-123"


class AdaptiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.folder = self.tmp / "workspace", self.tmp / "data"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc.py").write_text("def calculate(x): return x\n")
        (self.root / "tests/test_calc.py").write_text("import calc\n")
        subprocess.run(["git", "init", "-q"], check=True, cwd=self.root)
        subprocess.run(["git", "add", "."], check=True, cwd=self.root, stderr=subprocess.DEVNULL)
        self.enterContext(patch("pathlib.Path.home", return_value=self.tmp))
        self.log = self.tmp / ".copilot" / "session-state" / SID / "events.jsonl"
        self.log.parent.mkdir(parents=True)
        self.event = {"sessionId": SID, "cwd": str(self.root)}
        self.log_event("session.start", {"sessionId": SID, "context": {"cwd": str(self.root)}})
        self.log_event("user.message", {"content": PROMPT})
        self.api.script.requests.clear()
        self.api.script.responses = {"ok": {"summary": "evidence", "edits": []}}

    def log_event(self, typ, data, **extra):
        obj = {"timestamp": "2026-01-01T10:00:00Z", "type": typ, "data": data, **extra}
        with self.log.open("a", encoding="utf8") as out:
            out.write(json.dumps(obj) + "\n")

    def setup_hook(self, mode="hybrid", budget=5, limit=10, prompt=PROMPT, defer=False):
        cfg = dict(
            config(self.root, self.api),
            pilot=mode,
            strategy="adaptive",
            defer_validation=defer,
            client="vscode",
            allow=["*.py"],
            budget=budget,
            limit=limit,
            wait=10,
        )
        install(self.folder, Path("sg.py"), cfg, True)
        self.cfg = load(self.folder)
        return session_start(self.folder, dict(self.event, initialPrompt=prompt, source="new"))

    def post(self, tool="edit", args=None, code=0, **extra):
        return after_tool(
            self.folder,
            {
                **self.event,
                "toolName": tool,
                "toolArgs": args or {"path": str(self.root / "calc.py"), "new_str": "not sent"},
                "toolResult": {
                    "resultType": "success",
                    "textResultForLlm": "private raw log",
                    "toolTelemetry": {"metrics": {"exit_code": code}},
                },
                **extra,
            },
        )

    def _hook_process(self, wait):
        cfg = dict(
            config(self.root, self.api),
            pilot="hybrid",
            strategy="adaptive",
            client="vscode",
            allow=["*.py"],
            budget=1,
            wait=wait,
        )
        entry = Path("sg.py").resolve()
        install(self.folder, entry, cfg, True)
        event = dict(self.event, initialPrompt="Review calc.py for errors.", source="new")
        return subprocess.run(
            [sys.executable, "-E", str(entry), "session-start", str(self.folder)],
            input=json.dumps(event).encode(),
            capture_output=True,
            cwd=self.root,
            env=dict(os.environ, HOME=str(self.tmp), USERPROFILE=str(self.tmp)),
            timeout=15,
            check=True,
        )

    def test_adaptive_call_after_hook_exit_only_fills_its_meter(self):
        arrived, release = threading.Event(), threading.Event()
        original = Fixture.do_POST

        def hold(request):
            arrived.set()
            release.wait(timeout=20)
            original(request)

        self.api.script.responses["ok"]["summary"] = "private late draft"
        with patch.object(Fixture, "do_POST", hold):
            try:
                proc = self._hook_process(2)
                # A detached worker may still be starting when the hook times out.
                self.assertTrue(arrived.wait(timeout=5))
                self.assertEqual(json.loads(proc.stdout), {})
                pending = store.rows(self.folder)[0]["calls"][0]
                self.assertEqual(pending["status"], "deadline")
                self.assertNotIn("input", pending)
            finally:
                release.set()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            calls = store.rows(self.folder)[0]["calls"]
            if calls[0].get("request_status"):
                break
            time.sleep(0.05)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.api.script.requests), 1)
        call = calls[0]
        self.assertEqual((call["status"], call["request_status"]), ("deadline", "ok"))
        self.assertEqual(call["ms"], pending["ms"])
        self.assertGreater(call["request_ms"], 0)
        self.assertEqual(call["input"], 96)
        self.assertGreater(call["output"], 0)
        for text in ("private late draft", "calc.py", "claim", "content", "edits"):
            self.assertNotIn(text, json.dumps(call))

    def test_meter_cannot_repeat_an_existing_call_or_restore_deleted_ledger(self):
        from shadowgauge.core import digest
        from shadowgauge.pilot_request import _call

        self.setup_hook()
        cap = store.upcoming(self.folder, self.cfg, SID, "after_edit")
        brief = {"mode": "work", "task": "Review calc.py"}
        ref = store.reserve(
            self.folder,
            self.cfg,
            cap,
            "review",
            digest(brief),
            phase="after_edit",
            claim=digest(brief),
        )
        args = self.folder, ref, self.cfg["backup"], store.policy(self.cfg), time.monotonic() + 20
        with patch(
            "shadowgauge.core.timed_request", return_value={"status": "http_429"}
        ) as request:
            self.assertFalse(_call(*args, {})["dispatched"])
            self.assertEqual(_call(*args, brief)["status"], "http_429")
            self.assertFalse(_call(*args, brief)["dispatched"])
            request.assert_called_once()
            self.assertEqual(store.rows(self.folder)[0]["calls"][-1]["request_status"], "http_429")

        def uninstall(service, packet):
            (self.folder / "pilot.sqlite").unlink()
            return {"status": "ok", "input": 5}

        other = store.upcoming(self.folder, self.cfg, SID, "after_failure")
        ref = store.reserve(
            self.folder,
            self.cfg,
            other,
            "debug",
            digest(brief),
            phase="after_failure",
            claim=digest(brief),
        )
        with patch("shadowgauge.core.timed_request", side_effect=uninstall):
            _call(self.folder, ref, *args[2:], brief)
        self.assertFalse((self.folder / "pilot.sqlite").exists())

    def test_pipe_failure_preserves_the_dispatch_claim_and_worker_meter(self):
        from shadowgauge.core import digest
        from shadowgauge.pilot_request import _call, bridge

        self.setup_hook()
        brief = {"mode": "work", "task": "Review calc.py"}
        cap = store.upcoming(self.folder, self.cfg, SID, "after_edit")
        ref = store.reserve(
            self.folder,
            self.cfg,
            cap,
            "review",
            digest(brief),
            phase="after_edit",
            claim=digest(brief),
        )
        deadline = time.monotonic() + 20
        request = bridge(self.folder, self.cfg, ref, deadline)

        def lost_reply(*args, **kwargs):
            _call(self.folder, ref, self.cfg["backup"], store.policy(self.cfg), deadline, brief)
            raise BrokenPipeError

        with (
            patch("shadowgauge.pilot_request.subprocess.run", side_effect=lost_reply),
            patch(
                "shadowgauge.core.timed_request",
                return_value={"status": "ok", "input": 7, "output": 3},
            ),
        ):
            store.record(self.folder, ref, request(None, brief), {})
        call = store.rows(self.folder)[0]["calls"][-1]
        self.assertEqual(call["status"], "internal_error")
        self.assertTrue(call["dispatched"])
        self.assertEqual((call["input"], call["output"]), (7, 3))

    def test_adaptive_call_in_time_delivers_once(self):
        result = self._hook_process(8)
        self.assertIn("evidence", json.loads(result.stdout)["additionalContext"])
        self.assertEqual(len(self.api.script.requests), 1)
        call = store.rows(self.folder)[0]["calls"][0]
        self.assertEqual((call["status"], call["request_status"]), ("advice", "ok"))
        self.assertEqual(call["input"], 96)

    def test_parallel_roles_real_delivery_and_independent_followups(self):
        self.assertEqual(category(PROMPT), "implement")
        result = self.setup_hook()
        initial = self.api.script.requests
        self.assertEqual(len(initial), 2)
        units = [json.loads(req["messages"][1]["content"]) for req in initial]
        self.assertEqual(
            {u["kind"]: u["targets"] for u in units},
            {"implement": ["calc.py"], "test": ["tests/test_calc.py"]},
        )
        self.assertEqual(result["additionalContext"].count("\nWorker "), 2)
        self.log_event("hook.end", {"hookType": "sessionStart", "success": True, "output": result})
        self.log_event("user.message", {"content": "private child instructions"}, agentId="child")
        for response in (
            self.post(),
            self.post("powershell", {"command": "python -B -m unittest private_test"}, 1.0),
            self.post("task", {"prompt": "private child instructions"}),
        ):
            self.assertTrue(response)
            self.log_event(
                "hook.end", {"hookType": "postToolUse", "success": True, "output": response}
            )
        self.assertFalse(self.post())
        self.assertEqual(len(initial), 5)
        self.assertNotIn("private", json.dumps(initial))
        self.assertNotIn("not sent", json.dumps(initial))
        cfg = dict(self.cfg, since=0)
        store.sync(self.folder, cfg)
        rows = store.rows(self.folder)
        self.assertEqual(len(rows), 1)
        self.assertTrue(all(c["received"] for c in rows[0]["calls"]))
        self.assertEqual(offload(rows)["followup_received"], 1)
        report = make_report(rows, self.tmp / "reports")
        self.assertIn("Multi-unit", report.read_text("utf8"))
        for secret in ("private child", SID, "calc.py", "calculate", "private raw log"):
            self.assertNotIn(secret, json.dumps(rows))

    def test_compare_randomized_blocks_keep_skips_and_failures_separate(self):
        self.setup_hook(mode="native")
        policies = set()
        for pct, block in ((50, 2), (75, 4)):
            cfg = dict(self.cfg, pilot="compare", hybrid_percent=pct)
            policies.add(store.policy(cfg))
            draws = []
            for i in range(8):
                sid = f"block-{pct}-{i}"
                self.assertIsNone(
                    store.assign(self.folder, cfg, sid + "-skipped", "research", "paused")
                )
                draws.append(bool(store.assign(self.folder, cfg, sid, "research", None)))
                self.assertIsNone(store.assign(self.folder, cfg, sid, "research", None))
                if draws[-1]:
                    store.finish(self.folder, sid, "deadline", 50)
            for start in range(0, len(draws), block):
                self.assertEqual(sum(draws[start : start + block]), block - 1)
        self.assertEqual(len(policies), 2)
        self.assertEqual(self.api.script.requests, [])

    def test_subagent_completion_notification_does_not_replace_user_goal(self):
        self.setup_hook()
        note = "<system_notification>Agent is now idle.</system_notification>"
        session_start(self.folder, dict(self.event, prompt=note), True)
        self.assertTrue(self.post())
        data = json.loads(self.api.script.requests[-1]["messages"][1]["content"])
        self.assertEqual(data["task"], PROMPT)
        self.assertNotIn("system_notification", json.dumps(self.api.script.requests))

    def test_read_only_diagnosis_and_test_only_repair(self):
        self.setup_hook()
        for prompt, expected in (
            ("只读评审 calc.py 和 tests/test_calc.py", []),
            ("为 calc.py 写测试 tests/test_calc.py", ["tests/test_calc.py"]),
        ):
            self.log_event("user.message", {"content": prompt})
            session_start(self.folder, dict(self.event, prompt=prompt), True)
            result = self.post("bash", {"command": "pytest"}, 1)
            self.assertNotIn("Integrate correct edits", result["additionalContext"])
            request = json.loads(self.api.script.requests[-1]["messages"][1]["content"])
            self.assertEqual(request["task"], prompt)
            self.assertEqual(request["targets"], expected)

    def test_false_optout_does_not_revoke_but_explicit_optout_does(self):
        from shadowgauge.pilot import blocked

        self.assertFalse(blocked({}, "Add retry to the Arduino network driver"))
        self.assertEqual(blocked({}, "No network access"), "opt_out")
        self.assertEqual(blocked({}, "Do not send to candidate service"), "opt_out")

    def log_check(self, code, **extra):
        self.log_event(
            "tool.execution_start",
            {
                "toolCallId": "run",
                "toolName": "powershell",
                "arguments": {"command": "python -m pytest private_test.py"},
            },
            **extra,
        )
        self.log_event(
            "tool.execution_complete",
            {
                "toolCallId": "run",
                "success": True,
                "toolTelemetry": {"metrics": {"exit_code": code}},
            },
            **extra,
        )

    def test_deferred_validation_checks_on_edit_without_per_command_hook(self):
        self.setup_hook(defer=True)
        hooks = json.loads((self.root / ".github/hooks/shadowgauge.json").read_text("utf8"))[
            "hooks"
        ]
        self.assertNotIn("powershell", hooks["postToolUse"][0]["matcher"])
        self.assertNotEqual(
            store.policy(self.cfg), store.policy(dict(self.cfg, defer_validation=False))
        )
        self.assertTrue(self.post())
        self.assertFalse(self.post("powershell", {"command": "pytest"}, 1))
        self.assertFalse(self.post())
        self.log_check(1, agentId="nested")
        self.assertFalse(self.post())
        self.log_check(1.0)
        self.assertFalse(self.post(args={"path": "../calc.py"}))
        self.assertTrue(self.post())
        self.assertFalse(self.post())
        req = json.loads(self.api.script.requests[-1]["messages"][1]["content"])
        self.assertEqual(req["kind"], "debug")
        self.assertNotIn("private_test", json.dumps(req))
        self.assertEqual(len(self.api.script.requests), 4)

    def test_deferred_validation_ignores_recovered_or_old_failure(self):
        self.setup_hook(defer=True)
        self.log_check(1)
        self.log_check(0)
        self.assertTrue(self.post())
        self.log_check(1)
        second = "Fix calc.py for negative numbers"
        self.log_event("user.message", {"content": second})
        session_start(self.folder, dict(self.event, prompt=second), True)
        self.assertTrue(self.post())
        for payload in self.api.script.requests[-2:]:
            self.assertEqual(json.loads(payload["messages"][1]["content"])["kind"], "review")

    def test_remove_limit_live_no_session_restart_or_regroup(self):
        from shadowgauge.control import migrate, restore

        self.setup_hook(budget=1, limit=0)
        self.assertFalse(self.post())
        hook = self.root / ".github/hooks/shadowgauge.json"
        previous = hook.stat().st_mtime_ns
        with patch(
            "shadowgauge.control.uninstall", side_effect=AssertionError("should not uninstall")
        ):
            migrate(self.folder, Path("sg.py"), dict(self.cfg, budget=0), True)
        self.assertEqual(previous, hook.stat().st_mtime_ns)
        new = load(self.folder)
        self.assertEqual(new["budget"], 0)
        self.assertEqual(len(new["continued_sessions"]), 1)
        self.assertTrue(self.post())
        [row] = store.rows(self.folder)
        self.assertEqual(row["policy"], "mixed-" + row["assigned_policy"])
        self.assertEqual((row["arm"], len(row["calls"])), ("hybrid", 2))
        self.assertFalse(
            store.upcoming(self.folder, dict(new, allow=["other.py"]), SID, "after_failure")
        )
        restore(self.folder, self.root, new)
        self.assertEqual(load(self.folder)["budget"], 1)
        self.assertFalse(self.post("task"))

    def test_interrupted_followup_keeps_original_assignment_and_changed_policy(self):
        from dataclasses import replace

        from shadowgauge.control import migrate

        self.setup_hook(budget=1, limit=0)
        migrate(self.folder, Path("sg.py"), dict(self.cfg, budget=0), True)
        new = load(self.folder)
        cap = store.upcoming(self.folder, new, SID, "after_edit")
        ref = store.reserve(
            self.folder, new, replace(cap, progress="edit-1"), "fix", "x", phase="after_edit"
        )
        # The process may exit before a final result reaches the ledger.
        for expected in ("started", "advice"):
            [row] = store.rows(self.folder)
            self.assertEqual(row["assigned_policy"], store.policy(self.cfg))
            self.assertEqual(row["policy"], "mixed-" + row["assigned_policy"])
            call = row["calls"][-1]
            self.assertEqual((call["phase"], call["status"]), ("after_edit", expected))
            self.assertTrue(call["continued"])
            if expected == "started":
                store.record(self.folder, ref, {"status": "advice"}, {})

    def test_failed_hybrid_call_retains_provider_diagnostics_without_response_body(self):
        from shadowgauge.reliability import diagnose

        failure = diagnose("unknown_parameter: top_p. private detail", 400)
        trace = "req_" + "a" * 32
        reply = {
            "status": "http_400",
            "request_id": trace,
            "request_time": "2026-01-01T10:00:00Z",
            "failure": failure,
            "content": "private detail",
        }
        with patch("shadowgauge.core.timed_request", return_value=reply):
            self.setup_hook(prompt="Improve the function in calc.py.")
        [row] = store.rows(self.folder)
        [call] = row["calls"]
        self.assertEqual(call["kind"], "implement")
        self.assertEqual(call["request_id"], trace)
        self.assertEqual(call["failure"]["parameter"], "top_p")
        self.assertNotIn("private detail", json.dumps(row))

    def test_unknown_feedback_source_does_not_become_a_user_rating(self):
        self.setup_hook()
        [row] = store.rows(self.folder)
        with self.assertRaises(ValueError):
            store.feedback(self.folder, row["session"], "pass", "independant")
        self.assertEqual(store.rows(self.folder)[0]["quality"], "unknown")

    def test_remove_limit_never_restores_revoked_session(self):
        from shadowgauge.control import migrate

        self.setup_hook(budget=1)
        session_start(self.folder, dict(self.event, prompt="不要使用 candidate service"), True)
        migrate(self.folder, Path("sg.py"), dict(self.cfg, budget=0), True)
        self.assertFalse(load(self.folder)["continued_sessions"])
        self.assertFalse(self.post())

    def test_continuous_no_cap_and_idempotent_replays(self):
        self.setup_hook(budget=0, limit=0)
        self.assertTrue(self.post())
        self.assertFalse(self.post())
        self.assertTrue(self.post(args={"path": "tests/test_calc.py"}))
        self.assertTrue(
            self.post("task", {"name": "run", "prompt": "secret child task"}, toolCallId="id-1")
        )
        self.assertEqual(len(self.api.script.requests), 5)
        self.assertTrue(self.post("task", {"name": "other"}, toolCallId="id-2"))
        self.assertFalse(self.post("task", {"name": "run"}, toolCallId="id-1"))
        self.assertTrue(self.post("powershell", {"command": "pytest"}, 1, toolCallId="test-1"))
        (self.root / "calc.py").write_text("def calculate(x): return 2*x\n")
        self.assertTrue(self.post())
        self.assertFalse(self.post())
        self.assertEqual(len(self.api.script.requests), 8)
        self.assertNotIn("secret child task", json.dumps(self.api.script.requests))
        self.assertNotIn("id-2", json.dumps(store.rows(self.folder)))
        self.assertEqual(len(store.rows(self.folder)), 1)

    def test_continuous_sensitive_followup_only_suspends_its_turn(self):
        self.setup_hook(budget=0, limit=0)
        for prompt in ("x" * 32001, "sk-abcdefghijklmnopqrstuv"):
            self.log_event("user.message", {"content": prompt})
            session_start(self.folder, dict(self.event, prompt=prompt), True)
            self.assertFalse(self.post())
        self.log_event("user.message", {"content": "检查 calc.py"})
        session_start(self.folder, dict(self.event, prompt="检查 calc.py"), True)
        self.assertTrue(self.post())
        self.assertEqual(len(self.api.script.requests), 3)

    def test_named_files_do_not_hit_retrieval_count(self):
        names = [f"item{i}.py" for i in range(7)]
        for name in names:
            (self.root / name).write_text("pass")
        subprocess.run(["git", "add", *names], cwd=self.root, check=True, stderr=subprocess.DEVNULL)
        self.setup_hook(budget=0, prompt="Review " + " ".join(names))
        req = json.loads(self.api.script.requests[-1]["messages"][1]["content"])
        self.assertEqual({s["path"] for s in req["sources"]}, set(names))

    def test_continuous_repeated_prompt_after_a_day_and_optout(self):
        self.setup_hook(budget=0)
        self.assertTrue(self.post())
        with store.ledger(self.folder) as db:
            db.execute("UPDATE sessions SET started=0")
        self.assertTrue(self.post("task"))
        self.log_event("user.message", {"content": PROMPT, "messageId": "new-user-message"})
        session_start(self.folder, dict(self.event, prompt=PROMPT), True)
        self.assertTrue(self.post())
        self.assertFalse(self.post())
        session_start(self.folder, dict(self.event, prompt="不要使用 candidate service"), True)
        session_start(self.folder, dict(self.event, prompt=PROMPT), True)
        self.assertFalse(self.post("task"))

    def test_continuous_daily_limits_and_native_still_take_precedence(self):
        self.setup_hook(budget=0, limit=2)
        self.assertFalse(self.post())
        self.assertEqual(len(self.api.script.requests), 2)
        native = dict(self.cfg, pilot="native")
        self.assertFalse(store.assign(self.folder, native, "other", "test", None, "other"))
        self.assertIsNone(store.upcoming(self.folder, native, "other", "after_edit"))

    def test_continuous_deferred_failure_one_per_validation(self):
        self.setup_hook(defer=True, budget=0)
        for key in ("validation-a", "validation-b"):
            self.log_event(
                "tool.execution_start",
                {"toolCallId": key, "toolName": "bash", "arguments": {"command": "pytest"}},
            )
            self.log_event(
                "tool.execution_complete",
                {"toolCallId": key, "toolTelemetry": {"metrics": {"exit_code": 1}}},
            )
            self.assertTrue(self.post())
            self.assertFalse(self.post())
        self.assertEqual(
            [c["kind"] for c in store.rows(self.folder)[0]["calls"]][-2:], ["debug", "debug"]
        )

    def test_fixed_budget_last_slot_atomic(self):
        self.setup_hook(budget=3)
        barrier = threading.Barrier(2)

        def send(key):
            barrier.wait(timeout=5)
            return self.post("task", {"name": key}, toolCallId=key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(send, ("one", "two")))
        self.assertEqual(sum(map(bool, results)), 1)
        self.assertEqual(len(self.api.script.requests), 3)

    def test_duplicate_phase_is_atomic(self):
        self.setup_hook()
        barrier = threading.Barrier(2)

        def send(_):
            barrier.wait(timeout=4)
            return self.post()

        with ThreadPoolExecutor(max_workers=2) as pool:
            seen = list(pool.map(send, range(2)))
        self.assertEqual(sum(map(bool, seen)), 1)
        self.assertEqual(len(self.api.script.requests), 3)

    def test_concurrent_budget_and_duplicate_event(self):
        self.setup_hook(limit=1)
        self.assertEqual(len(self.api.script.requests), 1)
        self.assertFalse(self.post())
        self.assertFalse(
            session_start(self.folder, dict(self.event, initialPrompt=PROMPT, source="new"))
        )
        self.assertEqual(len(self.api.script.requests), 1)

    def test_latest_message_must_match_and_optout_revokes(self):
        self.setup_hook()
        second = "Fix calc.py for negative numbers"
        self.log_event("user.message", {"content": second})
        self.assertFalse(self.post())
        session_start(self.folder, dict(self.event, prompt=second), True)
        self.assertTrue(self.post())
        user = json.loads(self.api.script.requests[-1]["messages"][1]["content"])
        self.assertEqual(user["task"], second)
        session_start(
            self.folder, dict(self.event, prompt="do not send to candidate service"), True
        )
        self.assertFalse(self.post("task"))
        self.assertEqual(len(self.api.script.requests), 3)

    def test_no_sending_for_wrong_scope_or_paused(self):
        self.setup_hook()
        self.assertFalse(self.post(agentId="nested"))
        self.assertFalse(self.post(sessionId="wrong"))
        self.assertFalse(self.post(cwd=str(self.tmp)))
        self.assertFalse(self.post(args={"path": str(self.tmp / "calc.py")}))
        self.assertFalse(self.post(args={"path": "../calc.py"}))
        self.assertFalse(self.post(args={"path": "untracked.py"}))
        self.assertFalse(self.post("bash", {"command": "echo private"}, 1))
        (self.folder / "paused").touch()
        self.assertFalse(self.post())
        self.assertEqual(len(self.api.script.requests), 2)

    def test_native_and_opt_out_never_dispatch(self):
        self.assertFalse(self.setup_hook(mode="native"))
        self.assertFalse(self.post())
        self.assertEqual(self.api.script.requests, [])

    def test_inline_optout_blocks_followups(self):
        self.assertFalse(self.setup_hook(prompt="不要使用 ShadowGauge"))
        self.assertFalse(self.post())
        self.assertEqual(self.api.script.requests, [])

    def test_research_no_targets_and_no_duplicate_material(self):
        (self.root / "overview.md").write_text("calc examples")
        subprocess.run(
            ["git", "add", "overview.md"], check=True, cwd=self.root, stderr=subprocess.DEVNULL
        )
        self.setup_hook(prompt="先调研 calc.py 的设计方案，不修改代码")
        self.assertEqual(len(self.api.script.requests), 1)
        req = json.loads(self.api.script.requests[0]["messages"][1]["content"])
        self.assertEqual((req["kind"], req["targets"]), ("research", []))


class EvidenceTests(unittest.TestCase):
    def test_only_before_same_path_successful_new_lines(self):
        e = Evidence()
        ref = "abcd" * 5
        after = "  keep existing\nnew calculation\nreturn value\n"
        args = {"path": "a.py", "old_str": "keep existing", "new_str": after}
        e.begin(1, "edit", args, Path.cwd())
        draft = {
            "ref": ref,
            "status": "proposed",
            "edits": [{"path": "a.py", "before": "keep existing", "after": after}],
        }
        e.receive(f"Worker {ref} " + json.dumps(draft))
        e.complete(1, True)
        self.assertEqual(e.summary()["overlap_lines"], 0)
        e.begin(2, "edit", dict(args, path="b.py"), Path.cwd())
        e.complete(2, True)
        e.begin(3, "edit", args, Path.cwd())
        e.complete(3, False)
        self.assertEqual(e.summary()["overlap_lines"], 0)
        e.begin(4, "edit", args, Path.cwd())
        e.complete(4, True)
        self.assertEqual(e.summary()["overlap_lines"], 2)
        self.assertEqual(e.summary()["added_lines"], 4)
        self.assertNotIn("calculation", json.dumps(e.summary()))

    def test_denominators_include_hybrid_failures_not_native(self):
        rows = [
            {"arm": "native"},
            {"arm": "hybrid", "calls": [{"status": "deadline", "phase": "initial"}]},
            {
                "arm": "hybrid",
                "calls": [
                    {
                        "status": "proposed",
                        "phase": "initial",
                        "received": True,
                        "edits": 1,
                        "matched_disk": True,
                    },
                    {"status": "advice", "phase": "after_edit", "received": True},
                ],
            },
        ]
        m = offload(rows)
        self.assertEqual((m["hybrid_sessions"], m["received"], m["patches"]), (2, 2, 1))
        self.assertEqual(
            (m["multiple_unit_rate"], m["followup_rate"], m["exact_match_rate"]), (0.5, 0.5, 1)
        )
        self.assertIsNone(m["overlap_rate"])
