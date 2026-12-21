"""Replay dispatches without network, user sessions, or live edits."""

import datetime as dt
import io
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from shadowgauge import shadow
from shadowgauge.continuous import _init
from shadowgauge.core import Store, digest
from shadowgauge.report import generate
from shadowgauge.shadow_review import summary


class ShadowFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "source"
        self.root.mkdir()
        self.store = Store(self.home / "profile")
        self.cfg = {
            "client": "vscode",
            "root": str(self.root),
            "paired": True,
            "shadow": True,
            "allow": ["*"],
            "limit": 0,
            "backup": "install",
            "b": {"timeout": 20},
        }
        (self.store.folder / "settings.json").write_text(json.dumps(self.cfg), encoding="utf8")
        self.sid = "example"
        self.s = digest(self.sid)
        self.path = self.home / ".copilot/session-state" / self.sid / "events.jsonl"
        self.path.parent.mkdir(parents=True)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.ts = time.time()
        with self.store.db() as db:
            _init(db)
            db.execute("INSERT INTO nudges VALUES('tag',?,'eligible',0)", (self.ts - 1,))
            db.execute("INSERT INTO pair_sessions VALUES(?,'test','tag',NULL,0)", (self.s,))
        self.add("session.start", sessionId=self.sid, context={"cwd": str(self.root)})
        self.prompt = "Explain the unique calculation marker prompt-sentinel-5467."
        self.add(
            "tool.execution_start",
            toolName="task",
            toolCallId="c1",
            arguments={"prompt": self.prompt, "agent_type": "general-purpose"},
        )
        self.add(
            "tool.execution_start",
            toolName="task",
            toolCallId="c2",
            arguments={"prompt": self.prompt, "agent_type": "general-purpose"},
        )
        for i in (1, 2):
            self.add("subagent.started", str(i), toolCallId=f"c{i}", agentName="general-purpose")
        for i in (2, 1):
            self.add("assistant.message", str(i), content=f"Private result {i}")
            self.add(
                "subagent.completed",
                str(i),
                toolCallId=f"c{i}",
                agentName="general-purpose",
                model="native-1",
                durationMs=20 * i,
                totalTokens=103,
            )
        self.add("session.shutdown")

    def add(self, kind, child=None, **data):
        with self.path.open("a", encoding="utf8") as f:
            print(
                json.dumps(
                    {
                        "type": kind,
                        "agentId": child,
                        "timestamp": dt.datetime.fromtimestamp(
                            self.ts, dt.timezone.utc
                        ).isoformat(),
                        "data": data,
                    }
                ),
                file=f,
            )

    def dispatch(self):
        shadow.run(self.store.folder, self.s, digest(self.prompt), self.ts)

    def _passive(self, **extra):
        cfg = {**self.cfg, "unified": True, **extra}
        (self.store.folder / "settings.json").write_text(json.dumps(cfg), encoding="utf8")

    def test_child_no_recursion_is_not_user_opt_out(self):
        from shadowgauge.continuous import _reason, delegation_reason

        task = "Read stats.py and advise. Do not delegate to other agents."
        self.assertEqual(delegation_reason(task), "eligible")
        self.assertEqual(_reason(task), "opt_out")
        for refusal in (
            "Do not upload.",
            "Do not use ShadowGauge.",
            "不要外发",
            "Do not delegate.",
        ):
            self.assertEqual(delegation_reason(task + " " + refusal), "opt_out")

    def test_topic_alone_does_not_exclude_a_task(self):
        from shadowgauge.continuous import _reason, delegation_reason

        for prompt in (
            "Discuss password validation",
            "改进令牌过期测试，不要修改代码",
            "Plan offline tests with no external dependencies.",
            "No shared state. Analyze credentials handling.",
        ):
            self.assertEqual(_reason(prompt), "eligible")
        for prompt in ("No network.", "不要外发源码", "Skip pairing", "Never upload the source."):
            self.assertEqual(_reason(prompt), "opt_out")
        for prompt in (
            "Read-only. Do not use the network.",
            "No external tools. Check the report.",
        ):
            self.assertEqual(delegation_reason(prompt, frozen=True), "eligible")

    def test_cancelled_bound_worker_ends_observation_before_a_later_start(self):
        from shadowgauge.core import digest
        from shadowgauge.shadow import _find

        events = [
            ("tool.execution_complete", 1, {"toolCallId": "c", "success": False}, None),
            ("subagent.started", 121, {"toolCallId": "c"}, "child"),
        ]
        self.assertFalse(list(_find(events, digest("session\0c"), 0, 0, "session")))
        self.assertEqual(
            list(_find(events[1:], digest("session\0c"), 0, 0, "session")),
            [("c", "child", 121, None)],
        )

    def test_worker_side_effect_guard_does_not_relax_parent_or_transfer_rules(self):
        from shadowgauge.continuous import _reason, delegation_reason

        for guard in (
            "No external actions, no writes.",
            "No external actions, code or data, no writes.",
            "No external actions.",
            "No network.",
            "No network access and no writes. No external assets.",
            "No external actions. No network calls, no writes.",
        ):
            task = "Compare two designs. " + guard
            self.assertEqual(delegation_reason(task, frozen=True), "eligible")
            self.assertEqual(delegation_reason(task), "opt_out")
            self.assertEqual(_reason(task), "opt_out")
            for veto in (
                "No external services.",
                "No uploads.",
                "No network transfer to providers.",
                "No external APIs.",
                "Local only.",
                "Do not use ShadowGauge.",
                "Do not send these files.",
                "不要外发",
                "Skip pairing.",
            ):
                self.assertEqual(delegation_reason(task + " " + veto, frozen=True), "opt_out")
            self.assertEqual(
                delegation_reason(task + " password validation", frozen=True), "eligible"
            )
            self.assertEqual(
                delegation_reason(task + " password: example-value", frozen=True), "sensitive"
            )

    def test_delayed_batch_binds_each_enrolled_call_and_excludes_native_failures(self):
        from shadowgauge.continuous import on_event

        self._passive()
        cfg = {**self.cfg, "unified": True}
        self.path.write_bytes(b"")
        self.ts -= 32
        with self.store.db() as db:
            db.execute("UPDATE nudges SET ts=?", (self.ts - 1,))
        self.add("session.start", sessionId=self.sid, context={"cwd": str(self.root)})
        calls = {}
        for key, guard in (
            ("one", "no external actions"),
            ("two", "No external actions. No network access and no writes. No external assets"),
        ):
            args = {
                "agent_type": "sg-developer",
                "name": key,
                "model": "customendpoint/Provider A/service",
                "prompt": f"Assess the design. {guard}.\nSG_FILES []",
            }
            calls[key] = args
            self.add("tool.execution_start", toolName="task", toolCallId=key, arguments=args)
        self.ts += 32
        with patch.object(shadow, "spawn") as spawn:
            for args in calls.values():
                event = {"sessionId": self.sid, "toolName": "task", "toolArgs": args}
                changed = on_event(self.store.folder, cfg, event, False, True)["modifiedArgs"]
                self.assertEqual(changed["model"], args["model"])
                self.assertIn(args["prompt"].splitlines()[0], changed["prompt"])
                on_event(
                    self.store.folder,
                    cfg,
                    {**event, "toolResult": {"resultType": "success"}},
                    False,
                    True,
                )
        self.assertEqual(spawn.call_count, 2)
        self.add("subagent.started", "other", toolCallId="unrelated")
        for key in reversed(calls):
            self.add("subagent.started", key, toolCallId=key)
        self.add(
            "subagent.failed",
            "one",
            toolCallId="one",
            model=calls["one"]["model"],
            durationMs=132,
            error="private provider response",
        )
        self.add("subagent.cancelled", "two", toolCallId="two")
        self.add("session.shutdown")
        with patch("shadowgauge.shadow_agent.agent", return_value={"status": "ok"}) as agent:
            for call in spawn.call_args_list:
                folder, _, action, session, rid, launch, flag = call.args
                self.assertEqual((action, flag), ("shadow-run", "--enrolled"))
                shadow.run(folder, session, rid, float(launch), enrolled=True)
            self.assertEqual(agent.call_count, 2)
        rows = shadow.records(self.store, 0)
        stats = summary(rows, shadow.counts(self.store, 0))
        self.assertEqual((stats["started"], stats["observed"], stats["completed"]), (2, 2, 0))
        self.assertEqual(stats["stages"], {"failed": 1, "cancelled": 1})
        failed = next(r for r in rows if r["stage"] == "failed")
        self.assertEqual(failed["id"], digest(self.s + "\0one"))
        self.assertEqual(failed["a"]["model"], calls["one"]["model"])
        self.assertEqual(failed["reason"], "native_failed")
        self.assertNotIn("private provider response", json.dumps(rows))

    def test_recent_dispatch_after_large_unrelated_history(self):
        from shadowgauge.observe import _events

        old = {"timestamp": "2020-01-01T01:02:03Z", "type": "old", "data": {"txt": "记录" * 600}}
        with self.path.open("w", encoding="utf8") as stream:
            stream.write((json.dumps(old, ensure_ascii=False) + "\n") * 250)
        self.add("user.message", delivery="steering", content="more")
        self.add("tool.execution_start", toolName="task")
        recent = list(_events(self.path, since=self.ts - 10))
        self.assertLess(len(recent), 100)
        self.assertEqual([k for k, *_ in recent[-2:]], ["user.message", "tool.execution_start"])

    def test_seek_across_large_recent_record_bounds_repeated_reads(self):
        from shadowgauge.observe import _seek_recent

        recent = json.dumps(
            {"timestamp": dt.datetime.fromtimestamp(self.ts, dt.timezone.utc).isoformat()}
        )
        data = (recent + "\n" + "x" * (4 * 1024 * 1024) + "\n" + recent + "\n").encode()
        stream = io.BytesIO(data)
        with patch.object(stream, "seek", wraps=stream.seek) as seek:
            _seek_recent(stream, self.ts - 1)
            self.assertEqual(stream.tell(), 0)
            self.assertLess(seek.call_count, 12)

    def test_native_progress_is_scoped_and_does_not_count_incomplete_turns(self):
        from shadowgauge.shadow_trace import NativeTrace

        trace = NativeTrace(self.root, {})
        events = [
            ("assistant.turn_end", 1, {}, "child"),
            ("assistant.turn_start", 2, {}, "child"),
            ("assistant.message", 3, {"content": "unrelated"}, "sibling"),
            ("assistant.turn_end", 4, {}, "child"),
            ("assistant.turn_start", 5, {}, "child"),
            ("assistant.message", 6, {"content": "sensitive"}, "child"),
            ("assistant.turn_end", 7, {}, "child"),
            ("assistant.turn_start", 8, {}, "child"),
            ("tool.execution_start", 9, {"toolName": "view"}, "child"),
            ("assistant.turn_end", 10, {}, "child"),
            ("subagent.completed", 11, {"toolCallId": "key"}, "child"),
        ]
        saved = []
        result = shadow._observe(events, "key", "child", trace, lambda *args: saved.append(args))
        self.assertEqual(result, "ok")
        self.assertEqual(saved, [(1, 1, 4), (2, 1, 7), (3, 1, 10)])

    def test_ready_without_completion_is_neither_a_failure_nor_a_decision(self):
        row = {"source": "delegate", "stage": "running", "b": {"status": "ok"}}
        rows = [
            row,
            dict(row, stage="failed"),
            dict(row, b={"status": "invalid"}),
            dict(row, stage="collecting", native_finished=10),
            dict(row, source="passive"),
        ]
        stats = summary(rows)["handoff"]
        self.assertEqual(stats["candidate_pending_native"], 1)
        self.assertEqual(stats["decisions"], 0)
        self.assertEqual(stats["adopted"], {"a": 0, "b": 0})

    def test_candidate_metrics_visible_before_native_completion(self):
        saved = Event()
        save = shadow._save

        def observe_save(store, row):
            save(store, row)
            if row.get("b"):
                saved.set()

        def slow_native(*args):
            self.assertTrue(saved.wait(5))
            rows = shadow.records(self.store, 0)
            self.assertEqual(rows[0]["b"], {"status": "ok", "ms": 52})
            self.assertNotIn("Private", json.dumps(rows))
            self.assertEqual(summary(rows)["completed"], 0)
            return "cancelled"

        result = {"status": "ok", "ms": 52, "content": {"answer": "Private", "files": {}}}
        with (
            patch("shadowgauge.shadow_agent.agent", return_value=result),
            patch.object(shadow, "_save", side_effect=observe_save),
            patch.object(shadow, "_observe", side_effect=slow_native),
        ):
            self.dispatch()
        self.assertEqual(summary(shadow.records(self.store, 0))["by_arm"]["b"]["attempts"], 1)

    def test_unified_passive_fallback_observes_without_handoff(self):
        self._passive()
        log = self.path.read_text("utf8")
        candidate = {
            "status": "ok",
            "model": "b",
            "content": {"files": {}, "answer": "Private candidate"},
        }
        with (
            patch("shadowgauge.shadow_agent.freeze", return_value={"main.py": "x=1"}),
            patch("shadowgauge.shadow_agent.agent", return_value=candidate) as work,
            patch(
                "shadowgauge.provider.timed_request",
                return_value={"status": "ok", "model": "j", "content": "tie"},
            ),
            patch("shadowgauge.handoff.get", return_value=None),
            patch("shadowgauge.handoff.put") as put,
            patch("shadowgauge.handoff.publish") as publish,
            patch("shadowgauge.handoff.finish") as finish,
        ):
            self.dispatch()
        work.assert_called_once()
        for hook in (put, publish, finish):
            hook.assert_not_called()
        rows = shadow.records(self.store, 0)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "passive")
        self.assertIs(row["parity"], False)
        self.assertIs(row["comparable"], False)
        self.assertNotEqual(row["stage"], "skipped")
        # The ordinary task result and its log stay untouched, and no handoff is counted.
        self.assertEqual(self.path.read_text("utf8"), log)
        self.assertEqual(self.store.metrics()[0], [])
        self.assertNotIn("Private", json.dumps(rows))

    def test_parallel_same_prompt_distinct_calls_and_no_duplicate_charges(self):
        proposal = {"answer": "Private candidate", "files": {}}

        def fake(*args):
            return {
                "content": proposal,
                "status": "ok",
                "model": "candidate-1",
                "input": 4,
                "output": 8,
            }

        def judge(service, brief):
            self.assertEqual(brief["mode"], "blind")
            self.assertIn("Private result", brief["prompt"])
            self.assertNotIn("native-1", brief["prompt"])
            return {"status": "ok", "model": "judge-1", "content": "tie"}

        with (
            patch("shadowgauge.shadow_agent.agent", side_effect=fake) as work,
            patch("shadowgauge.provider.timed_request", side_effect=judge),
        ):
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(lambda _: self.dispatch(), range(3)))
            self.assertEqual(work.call_count, 2)
        rows = shadow.records(self.store, 0)
        self.assertEqual(sorted(r["a"]["ms"] for r in rows), [20, 40])
        self.assertEqual(summary(rows)["primary"], 2)
        self.assertEqual(summary(rows)["verdicts"]["tie"], 2)
        self.assertEqual(self.store.metrics()[0], [])
        html = generate(self.store, paired_root=self.root).read_text("utf8")
        self.assertIn("Background evaluation", html)
        exported = (self.store.folder / "shadow.csv").read_text("utf-8-sig")
        self.assertIn("judge-1", exported)
        for data in (html, exported, json.dumps(rows)):
            self.assertNotIn("Private", data)
            self.assertNotIn("prompt-sentinel-5467", data)

    def test_pause_wrong_session_opt_out_and_empty_agent_are_inert(self):
        with patch("shadowgauge.shadow_agent.agent") as work:
            shadow.run(self.store.folder, digest("other"), digest(self.prompt), self.ts)
            pause = self.store.folder / "paused"
            pause.touch()
            self.dispatch()
            pause.unlink()
            with self.store.db() as db:
                db.execute("UPDATE pair_sessions SET turn=NULL")
            self.dispatch()
            work.assert_not_called()
        self.assertEqual(shadow.records(self.store, 0), [])

    def test_budget_shared_and_atomic(self):
        def reserve(i):
            return shadow._claim(self.store, {"id": str(i), "ts": self.ts, "stage": "captured"}, 1)

        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(reserve, range(3))), 1)
        with self.assertRaises(ValueError):
            self.store.reserve({"id": "another", "ts": self.ts}, 1)
        self.assertEqual(len(shadow.records(self.store, 0)), 3)

    def test_callback_excludes_named_worker_and_passes_no_content(self):
        args = {"prompt": self.prompt, "agent_type": "shadowgauge"}
        entry = str(Path(__file__).resolve().parents[1] / "sg.py")
        cfg = {**self.cfg, "entry": entry}
        with patch("sys.argv", [entry]), patch("subprocess.Popen") as start:
            shadow.launch(self.store.folder, cfg, self.s, args)
            start.assert_not_called()
            shadow.launch(self.store.folder, cfg, self.s, dict(args, agent_type="general-purpose"))
            start.assert_called_once()
            self.assertNotIn(self.prompt, str(start.call_args))

    def test_shadow_count_and_online_guard_reset_on_next_request(self):
        from shadowgauge.integrations import session_start

        event = {"sessionId": self.sid, "cwd": str(self.root)}
        folder = self.store.folder
        task = {
            **event,
            "toolName": "task",
            "toolArgs": {"mode": "background", "agent_type": "general-purpose"},
            "toolResult": {"resultType": "success"},
        }
        session_start(folder, {**task, "toolResult": {"resultType": "failure"}}, tool=True)
        for _ in range(3):
            session_start(folder, task, tool=True)
        observed = shadow.counts(self.store, 0)
        self.assertEqual(observed, {"tag": 3})
        metrics = summary([{"opportunity": "tag", "started": True}], observed)
        self.assertEqual(metrics["unmatched"], 2)
        self.assertAlmostEqual(metrics["coverage"], 1 / 3)
        self.assertEqual(summary([], observed)["coverage"], 0)
        prepare = {**event, "toolName": "shadowgauge-sg_prepare"}
        self.assertEqual(session_start(folder, prepare, tool=True)["permissionDecision"], "deny")
        self.assertEqual(
            session_start(folder, {**event, "toolName": "shadowgauge-sg_worker"}, tool=True), {}
        )
        session_start(folder, {**event, "prompt": "Now review my document"}, True)
        self.assertEqual(session_start(folder, prepare, tool=True), {})
        self.assertEqual(shadow.counts(self.store, 0), observed)

    def test_extra_view_allows_replayed_patch_only(self):
        def replay(events, key, child, trace, progress, cfg=None):
            trace.feed(
                "tool.execution_start", {"toolName": "view", "arguments": {"path": "private.txt"}}
            )
            trace.feed("assistant.message", {"content": "raw reading"})
            trace.feed(
                "tool.execution_start",
                {
                    "toolName": "edit",
                    "arguments": {"path": "main.py", "old_str": "x=1", "new_str": "x=2"},
                    "toolCallId": "x",
                },
            )
            trace.feed("tool.execution_complete", {"success": True, "toolCallId": "x"})
            return "ok"

        candidate = {
            "status": "ok",
            "model": "b",
            "content": {"files": {"main.py": "x=3"}, "answer": "extra"},
        }
        with (
            patch("shadowgauge.shadow._observe", side_effect=replay),
            patch("shadowgauge.shadow_agent.freeze", return_value={"main.py": "x=1"}),
            patch("shadowgauge.shadow_agent.agent", return_value=candidate),
            patch(
                "shadowgauge.provider.timed_request",
                return_value={"status": "ok", "content": "tie", "model": "c"},
            ) as ask,
        ):
            self.dispatch()
        prompt = ask.call_args.args[1]["prompt"]
        self.assertIn("x=2", prompt)
        self.assertNotIn("private.txt", prompt)
        self.assertNotIn("raw reading", prompt)
        row = shadow.records(self.store, 0)[0]
        self.assertTrue(row["native_extra_sources"])
        self.assertFalse(row["comparable"])
        self.assertEqual(row["stage"], "judged")

    def test_default_agent_and_observer_failure_do_not_change_dispatch(self):
        from shadowgauge.integrations import session_start

        entry = str(Path(__file__).resolve().parents[1] / "sg.py")
        cfg = {**self.cfg, "entry": entry}
        (self.store.folder / "settings.json").write_text(json.dumps(cfg), "utf8")
        event = {
            "sessionId": self.sid,
            "cwd": str(self.root),
            "toolName": "task",
            "toolArgs": {"prompt": self.prompt},
        }
        with patch("sys.argv", [entry]), patch("subprocess.Popen", side_effect=OSError) as start:
            self.assertEqual(session_start(self.store.folder, event, tool=True), {})
            start.assert_called_once()

    def test_sensitive_prompt_never_reaches_api(self):
        text = "Review my password and credentials"
        self.path.write_text(self.path.read_text("utf8").replace(self.prompt, text), "utf8")
        with patch("shadowgauge.shadow_agent.agent") as request:
            shadow.run(self.store.folder, self.s, digest(text), self.ts)
            request.assert_not_called()
        rows = shadow.records(self.store, 0)
        self.assertEqual(rows[0]["stage"], "skipped")
        self.assertNotIn("password", str(rows))

    def test_shell_or_ambiguous_context_not_scored_as_a_win(self):
        body = self.path.read_text("utf8").splitlines()
        idx = next(i for i, line in enumerate(body) if '"assistant.message"' in line)
        body.insert(
            idx,
            json.dumps(
                {
                    "type": "tool.execution_start",
                    "agentId": "1",
                    "timestamp": dt.datetime.fromtimestamp(self.ts, dt.timezone.utc).isoformat(),
                    "data": {
                        "toolName": "powershell",
                        "arguments": {"command": "sensitive-output"},
                    },
                }
            ),
        )
        self.path.write_text("\n".join(body) + "\n", "utf8")
        with (
            patch(
                "shadowgauge.shadow_agent.agent",
                return_value={"status": "ok", "content": {"files": {}, "answer": "B"}},
            ),
            patch("shadowgauge.provider.timed_request") as judge,
        ):
            self.dispatch()
            judge.assert_not_called()
        rows = shadow.records(self.store, 0)
        self.assertTrue(rows[0]["native_used_shell"])
        self.assertEqual(rows[0]["stage"], "unscored")
        self.assertNotIn("sensitive-output", str(rows))

    def _shell_edit_replay(
        self, command="sed -i s/x=1/x=2/ main.py", output="raw-shell-output-991"
    ):
        def replay(events, key, child, trace, progress, cfg=None):
            trace.feed(
                "tool.execution_start",
                {"toolName": "bash", "arguments": {"command": command}, "toolCallId": "s"},
            )
            trace.feed(
                "tool.execution_complete",
                {"success": True, "toolCallId": "s", "result": {"content": output}},
            )
            trace.feed(
                "tool.execution_start",
                {
                    "toolName": "edit",
                    "arguments": {"path": "main.py", "old_str": "x=1", "new_str": "x=2"},
                    "toolCallId": "e",
                },
            )
            trace.feed("tool.execution_complete", {"success": True, "toolCallId": "e"})
            trace.feed("assistant.message", {"content": "shell-answer-777"})
            return "ok"

        return replay

    def _run_shell_case(self, snapshot, files):
        for name, text in files.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf8")
        (self.root / "unrelated_secret.txt").write_text("unrelated-content-123", encoding="utf8")
        candidate = {
            "status": "ok",
            "model": "b",
            "content": {"files": {"main.py": "x=3"}, "answer": "cand"},
        }
        with (
            patch("shadowgauge.shadow._observe", side_effect=self._shell_edit_replay()),
            patch("shadowgauge.shadow_agent.freeze", return_value=dict(snapshot)),
            patch("shadowgauge.shadow_agent.agent", return_value=candidate),
            patch(
                "shadowgauge.provider.timed_request",
                return_value={"status": "ok", "content": "tie", "model": "c"},
            ) as ask,
        ):
            self.dispatch()
        return ask, shadow.records(self.store, 0)

    def _assert_no_leak(self, *blobs):
        for blob in blobs:
            for secret in (
                "raw-shell-output-991",
                "sed -i",
                "shell-answer-777",
                "unrelated_secret.txt",
                "unrelated-content-123",
            ):
                self.assertNotIn(secret, blob)

    def test_shell_edit_with_matching_workspace_gets_secondary_blind_review(self):
        ask, rows = self._run_shell_case(
            {"main.py": "x=1", "util.py": "y=1"},
            {"main.py": "x=2", "util.py": "y=1"},
        )
        row = rows[0]
        self.assertTrue(row["native_used_shell"])
        self.assertFalse(row.get("comparable", False))
        self.assertTrue(row["scope_verified"])
        self.assertEqual(ask.call_count, 1)
        brief = ask.call_args.args[1]
        self.assertEqual(brief["mode"], "blind")
        self.assertIn("x=2", brief["prompt"])
        self._assert_no_leak(brief["prompt"])
        self.assertEqual(row["stage"], "judged")
        self.assertEqual(summary(rows)["primary"], 0)
        self._assert_no_leak(json.dumps(rows), json.dumps(summary(rows)))

    def test_shell_edit_with_drifted_workspace_is_unscored(self):
        ask, rows = self._run_shell_case(
            {"main.py": "x=1", "util.py": "y=1"},
            {"main.py": "x=2", "util.py": "y=CHANGED_BY_SHELL"},
        )
        ask.assert_not_called()
        row = rows[0]
        self.assertTrue(row["native_used_shell"])
        self.assertEqual(row["stage"], "unscored")
        self.assertFalse(row.get("comparable", False))
        self.assertNotIn("verdict", row)
        self.assertEqual(summary(rows)["primary"], 0)
        self._assert_no_leak(json.dumps(rows))
        self.assertNotIn("CHANGED_BY_SHELL", json.dumps(rows))

    def test_shell_edit_with_missing_scoped_file_is_unscored(self):
        ask, rows = self._run_shell_case(
            {"main.py": "x=1", "gone.py": "z=1"},
            {"main.py": "x=2"},
        )
        ask.assert_not_called()
        row = rows[0]
        self.assertEqual(row["stage"], "unscored")
        self.assertFalse(row.get("comparable", False))
        self._assert_no_leak(json.dumps(rows))
