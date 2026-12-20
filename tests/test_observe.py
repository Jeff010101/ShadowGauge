import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shadowgauge.context_report import READS, WRITES
from shadowgauge.core import digest
from shadowgauge.observe import PILOT, summaries

READ, WRITE = min(READS), min(WRITES)
SID, PROMPT = "raw-session-1234", "secret prompt text xyz"


def ts(s):
    return f"2024-05-01T10:00:{s:02d}+00:00"


def ev(typ, s, data=None, eid=None):
    e = {"type": typ, "timestamp": ts(s), "data": data or {}}
    if eid is not None:
        e["id"] = eid
    return json.dumps(e)


class ObserveTest(unittest.TestCase):
    def setUp(self):
        self._a, self._b = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.root, self.state = Path(self._a.name), Path(self._b.name)

    def tearDown(self):
        self._a.cleanup()
        self._b.cleanup()

    def start(self, cwd=None, sid=SID):
        return ev(
            "session.start",
            0,
            {
                "sessionId": sid,
                "selectedModel": "gpt-x",
                "reasoningEffort": "high",
                "context": {"cwd": str(cwd or self.root)},
            },
            "s",
        )

    def write(self, lines, name="a", tail=""):
        d = self.state / name
        d.mkdir()
        (d / "events.jsonl").write_text("\n".join(lines) + "\n" + tail, encoding="utf-8")

    def run_(self, since=0):
        return list(summaries(self.root, since, state_dir=self.state))

    def full(self):
        return [
            self.start(),
            ev("user.message", 1, {"content": PROMPT}, "u1"),
            ev("user.message", 1, {"content": PROMPT}, "u1"),
            ev(
                "hook.end",
                1,
                {"success": True, "output": {"additionalContext": PILOT + " ctx"}},
                "h",
            ),
            ev("assistant.turn_start", 2, {}, "t1"),
            ev("tool.execution_start", 3, {"toolCallId": "c1", "toolName": READ}, "r1"),
            ev(
                "tool.execution_complete",
                4,
                {
                    "toolCallId": "c1",
                    "toolTelemetry": {"metrics": {"result_token_count": 50}},
                },
                "r2",
            ),
            ev("tool.execution_start", 5, {"toolCallId": "c2", "toolName": WRITE}, "w1"),
            ev("assistant.turn_end", 6, {}, "e1"),
            ev("user.message", 7, {"content": PROMPT}, "u2"),
            ev("assistant.turn_start", 8, {}, "t2"),
            ev("assistant.turn_end", 11, {}, "e2"),
            ev(
                "session.shutdown",
                12,
                {
                    "totalNanoAiu": 7,
                    "modelMetrics": {
                        "gpt-x": {
                            "usage": {
                                "inputTokens": 10,
                                "outputTokens": 5,
                                "reasoningTokens": -1,
                            }
                        }
                    },
                },
                "z",
            ),
        ]

    def shutdown(self, data):
        return self.full()[:-1] + [ev("session.shutdown", 12, dict(data, totalNanoAiu=7), "z")]

    def test_shutdown_usage_combines_all_models_and_parent_is_main_only(self):
        parent = {"inputTokens": 10, "outputTokens": 5, "cacheReadTokens": 3}
        self.write(
            self.shutdown(
                {
                    "modelMetrics": {
                        "gpt-x": {"usage": parent},
                        "alternate": {
                            "usage": {"inputTokens": 7, "outputTokens": 2, "cacheReadTokens": 1}
                        },
                    },
                    "agentMetrics": {"main": {"modelMetrics": {"gpt-x": {"usage": parent}}}},
                }
            )
        )
        [s] = self.run_()
        self.assertEqual(
            s["copilot_usage"], {"inputTokens": 17, "outputTokens": 7, "cacheReadTokens": 4}
        )
        self.assertEqual(s["parent_usage"], parent)
        # Child models in client-wide metrics are not a parent model change.
        self.assertFalse(s["model_changed"])

    def test_auto_selection_distinguishes_initial_routing_from_a_model_change(self):
        start = self.start().replace('"gpt-x"', '"auto"')
        lines = [start, ev("user.message", 1, {"content": PROMPT})]
        lines.append(ev("assistant.message", 2, {"model": "customendpoint/gpt-x"}))
        lines.append(ev("assistant.message", 3, {"model": "gpt-x"}))
        self.write(lines)
        [r] = self.run_()
        self.assertEqual(
            (r["model"], r["actual_models"], r["model_changed"]), ("auto", ["gpt-x"], False)
        )
        with (self.state / "a" / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(ev("assistant.message", 4, {"model": "gpt-y"}) + "\n")
        [r] = self.run_()
        self.assertTrue(r["model_changed"])
        self.assertEqual(r["actual_models"], ["gpt-x", "gpt-y"])

    def test_usage_fields_missing_negative_or_boolean_in_any_model_stay_absent(self):
        self.write(
            self.shutdown(
                {
                    "modelMetrics": {
                        "gpt-x": {
                            "usage": {
                                "inputTokens": 10,
                                "outputTokens": 5,
                                "reasoningTokens": 4,
                                "cacheWriteTokens": True,
                            }
                        },
                        "alternate": {
                            "usage": {"inputTokens": 2, "outputTokens": -1, "cacheWriteTokens": 1}
                        },
                    },
                    "agentMetrics": {
                        "main": {
                            "modelMetrics": {
                                "gpt-x": {"usage": {"inputTokens": False, "outputTokens": 5}}
                            }
                        }
                    },
                }
            )
        )
        [s] = self.run_()
        self.assertEqual(s["copilot_usage"], {"inputTokens": 12})
        self.assertEqual(s["parent_usage"], {"outputTokens": 5})
        for key in ("outputTokens", "reasoningTokens", "cacheWriteTokens", "cacheReadTokens"):
            self.assertNotIn(key, s["copilot_usage"])

    def test_host_without_main_agent_metrics_keeps_parent_unknown_and_no_identifiers(self):
        lines = self.shutdown(
            {
                "modelMetrics": {
                    "gpt-x": {"usage": {"inputTokens": 10}},
                    "alternate": {"usage": {"inputTokens": 4}},
                },
                "agentMetrics": {
                    "private-agent-id": {
                        "modelMetrics": {"alternate": {"usage": {"inputTokens": 4}}}
                    }
                },
            }
        )
        lines.insert(-1, ev("assistant.message", 9, {"model": "gpt-y", "content": PROMPT}))
        self.write(lines)
        [s] = self.run_()
        self.assertEqual(s["copilot_usage"], {"inputTokens": 14})
        self.assertIsNone(s["parent_usage"])
        self.assertTrue(s["model_changed"])
        blob = json.dumps(s)
        for bad in ("private-agent-id", SID, PROMPT, str(self.root), str(self.state)):
            self.assertNotIn(bad, blob)

    def step(self, i, name, args, agent=None, success=True, code=None):
        data = {"toolCallId": str(i), "toolName": name, "arguments": args}
        done = {"toolCallId": str(i), "success": success}
        if code is not None:
            done["toolTelemetry"] = {"metrics": {"exit_code": code}}
        out = []
        for typ, d in (("tool.execution_start", data), ("tool.execution_complete", done)):
            e = json.loads(ev(typ, 5 + i, d))
            if agent:
                e["agentId"] = agent
            out.append(json.dumps(e))
        return out

    def test_parent_repairs_after_failed_check_exclude_child_events(self):
        cmd = {"command": "python -m unittest"}

        def put(name):
            return {"path": str(self.root / name)}

        steps = [
            ("bash", cmd, None, 1),  # parent fails: repair window opens
            ("bash", cmd, "kid", 0),  # child pass must not close it
            (WRITE, put("kid.py"), "kid", None),  # child write is not counted
            (WRITE, put("a.py"), None, None),  # counted
            (WRITE, {"path": str(self.state / "x.py")}, None, None),  # out of scope
            ("bash", cmd, None, 0),  # parent pass closes the window
            (WRITE, put("b.py"), None, None),  # after success: not counted
            ("bash", cmd, "kid", 1),  # child failure must not reopen it
            (WRITE, put("c.py"), None, None),  # not counted
        ]
        lines = self.full()[:7]
        for i, (name, args, agent, code) in enumerate(steps):
            lines += self.step(i, name, args, agent, code=code)
        self.write(lines)
        [s] = self.run_()
        self.assertEqual((s["parent_failed_checks"], s["parent_repairs"]), (1, 1))
        blob = json.dumps(s)
        for bad in ("a.py", "unittest", str(self.root)):
            self.assertNotIn(bad, blob)

    def test_prompt_hook_overhead_only_for_first_matching_request(self):
        for i, (sid, prompt) in enumerate([(SID, PROMPT), ("nested", PROMPT), (SID, "other")]):
            lines = self.full()
            lines.insert(
                1,
                ev(
                    "hook.start",
                    0,
                    {
                        "hookType": "userPromptSubmitted",
                        "input": {"sessionId": sid, "prompt": prompt},
                    },
                ),
            )
            self.write(lines, str(i))
            from shadowgauge.observe import _summary

            _, row = _summary(self.state / str(i) / "events.jsonl")
            self.assertEqual(row["submit_to_done_s"], 11 if i == 0 else None)
            self.assertEqual(row["submit_to_first_turn_ms"], 2000 if i == 0 else None)
            self.assertEqual(row["wall_s"], 10)
            self.assertNotIn(PROMPT, json.dumps(row))

    def test_multi_turn_timing_packet_dedup_metrics(self):
        self.write(self.full())
        [s] = self.run_()
        self.assertEqual((s["messages"], s["turns"]), (2, 2))
        self.assertTrue(s["complete"])
        self.assertFalse(s["interrupted"])
        self.assertEqual(s["wall_s"], 10.0)
        self.assertEqual(s["parent_turn_s"], 7.0)
        self.assertEqual(s["first_turn_wait_ms"], 1000)
        self.assertEqual(s["first_edit_s"], 4.0)
        self.assertTrue(s["packet"])
        self.assertEqual((s["reads"], s["read_tokens"], s["writes"]), (1, 50, 1))
        self.assertEqual(s["copilot_nano_aiu"], 7)
        self.assertEqual(s["copilot_usage"], {"inputTokens": 10, "outputTokens": 5})
        self.assertEqual((s["model"], s["effort"]), ("gpt-x", "high"))
        self.assertFalse(s["model_changed"])
        self.assertEqual((s["errors"], s["questions"]), (0, 0))

    def test_privacy(self):
        self.write(self.full())
        [s] = self.run_()
        self.assertEqual(s["session"], digest(SID))
        blob = json.dumps(s)
        for bad in (PROMPT, SID, str(self.root), str(self.state)):
            self.assertNotIn(bad, blob)

    def test_history_shell_and_file_tokens_are_separate(self):
        lines = self.full()[:7]
        for name, tokens in (("session_store_sql", 23), ("powershell", 50), ("read_powershell", 6)):
            args = {"command": "python -m unittest", "query": PROMPT}
            metrics = {"result_token_count": tokens, "exit_code": 0}
            lines.extend(
                [
                    ev(
                        "tool.execution_start",
                        5,
                        {"toolCallId": name, "toolName": name, "arguments": args},
                    ),
                    ev(
                        "tool.execution_complete",
                        6,
                        {"toolCallId": name, "toolTelemetry": {"metrics": metrics}},
                    ),
                ]
            )
        self.write(lines)
        [s] = self.run_()
        self.assertEqual((s["history_queries"], s["history_result_tokens"]), (1, 23))
        self.assertEqual((s["shell_calls"], s["shell_result_tokens"]), (2, 56))
        self.assertEqual(s["read_tokens"], 50)
        self.assertNotIn(PROMPT, json.dumps(s))
        self.assertNotIn("unittest", json.dumps(s))

    def test_pending_shell_does_not_count_as_zero_tokens(self):
        self.write(
            self.full()[:7]
            + [ev("tool.execution_start", 5, {"toolCallId": "p", "toolName": "bash"})]
        )
        [s] = self.run_()
        self.assertIsNone(s["shell_result_tokens"])
        self.assertEqual(s["history_result_tokens"], 0)

    def test_background_agent_never_becomes_a_user_or_ends_parent(self):
        def child(kind, n, **data):
            return json.dumps(dict(json.loads(ev(kind, n, data)), agentId="private-agent-id"))

        lines = self.full()[:7] + [
            child("subagent.started", 5, model="alternate"),
            child("user.message", 6, content=PROMPT),
            child("assistant.turn_start", 7),
            child("assistant.message", 8, model="alternate"),
            # A child may reuse a tool identifier from the main conversation.
            child("tool.execution_start", 9, toolCallId="c1", toolName=READ),
            child(
                "tool.execution_complete",
                10,
                toolCallId="c1",
                toolTelemetry={"metrics": {"result_token_count": 13}},
            ),
            child("assistant.turn_end", 11),
            child("session.shutdown", 12, totalNanoAiu=33),
            child(
                "subagent.completed",
                13,
                model="alternate",
                totalTokens=777,
                durationMs=2000,
                totalToolCalls=1,
                result=PROMPT,
            ),
            ev("assistant.turn_end", 14),
        ]
        self.write(lines)
        [s] = self.run_()
        self.assertEqual((s["messages"], s["turns"], s["subagent_turns"]), (1, 1, 1))
        self.assertEqual((s["subagents"], s["subagent_completions"]), (1, 1))
        self.assertEqual(s["subagent_models"], ["alternate"])
        self.assertEqual(
            s["subagent_usage"],
            [{"model": "alternate", "totalTokens": 777, "durationMs": 2000, "totalToolCalls": 1}],
        )
        self.assertFalse(s["model_changed"])
        self.assertEqual((s["reads"], s["read_tokens"], s["subagent_tool_calls"]), (2, 63, 1))
        self.assertEqual(s["state"], "open")
        self.assertIsNone(s["copilot_nano_aiu"])
        self.assertNotIn("private-agent-id", json.dumps(s))
        lines.extend(
            [
                ev("session.usage_checkpoint", 15, {"totalNanoAiu": 14}),
                child("abort", 16),
                child("user.message", 17, content=PROMPT),
            ]
        )
        (self.state / "a" / "events.jsonl").write_text("\n".join(lines), encoding="utf-8")
        [s] = self.run_()
        self.assertTrue(s["complete"])
        self.assertEqual((s["messages"], s["wall_s"], s["copilot_nano_aiu"]), (1, 13, 14))
        self.assertLessEqual(s["parent_turn_s"], s["wall_s"])

    def test_checkpoint_during_background_task_is_not_completion(self):
        def child(kind, n):
            return json.dumps(dict(json.loads(ev(kind, n)), agentId="async"))

        checkpoint = {"totalNanoAiu": 7}
        lines = self.full()[:7] + [
            child("subagent.started", 6),
            ev("assistant.turn_end", 7),
            ev("session.usage_checkpoint", 8, checkpoint),
            child("assistant.turn_start", 9),
        ]
        self.write(lines)
        [s] = self.run_()
        self.assertEqual((s["state"], s["subagents_pending"]), ("background", 1))
        self.assertFalse(s["complete"])
        self.assertIsNone(s["wall_s"])
        self.assertEqual(s["copilot_nano_aiu"], 7)
        log = self.state / "a" / "events.jsonl"
        lines.extend([child("assistant.turn_end", 12), child("subagent.completed", 13)])
        log.write_text("\n".join(lines), encoding="utf-8")
        [s] = self.run_()
        self.assertEqual(s["state"], "open")
        self.assertFalse(s["complete"])
        lines.extend(
            [
                ev("assistant.turn_start", 15),
                ev("assistant.turn_end", 18),
                ev("session.usage_checkpoint", 19, checkpoint),
            ]
        )
        log.write_text("\n".join(lines), encoding="utf-8")
        [s] = self.run_()
        self.assertEqual((s["state"], s["wall_s"], s["turns"]), ("complete", 17, 2))

    def test_only_successful_project_writes_count_as_workspace_edits(self):
        lines = self.full()[:7]
        for i, (path, success) in enumerate(
            (
                (str(self.state / "scratch.py"), True),
                (str(self.root / "failed.py"), False),
                ("../scratch", True),
                (str(self.root / "real.py"), True),
            )
        ):
            call = {"toolCallId": str(i), "parentToolCallId": "nested"}
            lines.append(
                ev(
                    "tool.execution_start",
                    5 + 2 * i,
                    dict(call, toolName=WRITE, arguments={"path": path}),
                )
            )
            lines.append(ev("tool.execution_complete", 6 + 2 * i, dict(call, success=success)))
        self.write(lines)
        written = {}
        [s] = summaries(self.root, 0, state_dir=self.state, written=written)
        self.assertEqual((s["writes"], s["workspace_writes"]), (4, 1))
        self.assertEqual(s["first_workspace_edit_s"], 11)
        self.assertEqual(written, {digest(SID): {str(self.root / "real.py")}})
        self.assertNotIn("real.py", json.dumps(s))

    def test_linked_worktree_is_counted_separately_and_never_passed_to_readback(self):
        (self.root / ".git").mkdir()
        nested = self.root / "nested"
        other = self.root.with_name("related worktree")
        roots = [self.root, nested, other]
        listing = "".join(f"worktree {path.as_posix()}\0HEAD abc\0\0" for path in roots)
        lines = self.full()[:7]
        for i, tree in enumerate([*roots, self.state]):
            data = {
                "toolName": WRITE,
                "toolCallId": str(i),
                "arguments": {"path": str(tree / "same.py")},
            }
            lines.extend(
                [
                    ev("tool.execution_start", 5, data),
                    ev("tool.execution_complete", 6, {"toolCallId": str(i), "success": True}),
                ]
            )
        self.write(lines)
        written = {}
        with patch(
            "shadowgauge.observe.subprocess.check_output", return_value=listing.encode()
        ) as git:
            [s] = summaries(self.root, 0, state_dir=self.state, written=written)
        self.assertEqual(git.call_count, 1)
        self.assertEqual(git.call_args.kwargs["cwd"], self.root.resolve())
        self.assertEqual(
            (s["writes"], s["workspace_writes"], s["linked_worktree_writes"]), (4, 1, 2)
        )
        self.assertEqual(written, {digest(SID): {str(self.root / "same.py")}})
        self.assertNotIn("related worktree", json.dumps(s))
        with patch("shadowgauge.observe.subprocess.check_output", side_effect=OSError):
            [s] = self.run_()
        self.assertEqual(s["linked_worktree_writes"], 0)

    def test_wrong_cwd_and_date(self):
        self.write([self.start(cwd=self.state)] + self.full()[1:])
        self.assertEqual(self.run_(), [])
        self.write(self.full(), name="new")
        self.assertEqual(self.run_(since=4102444800), [])
        self.assertEqual(len(self.run_()), 1)

    def test_incomplete_and_partial(self):
        self.write(self.full()[:5], tail='{"type": "assistant.turn_end", "timest')
        [s] = self.run_()
        self.assertFalse(s["complete"])
        self.assertFalse(s["interrupted"])
        self.assertIsNone(s["wall_s"])
        self.assertEqual(s["turns"], 1)

    def test_one_failed_read_keeps_partial_measurements_out_of_totals(self):
        lines = self.full()[:7] + [
            ev("tool.execution_start", 5, {"toolCallId": "extra", "toolName": READ}),
            ev("tool.execution_complete", 6, {"toolCallId": "extra", "success": False}),
        ]
        self.write(lines)
        [s] = self.run_()
        self.assertIsNone(s["read_tokens"])
        self.assertEqual(
            s["tool_results"]["read"], {"calls": 2, "measured": 1, "observed_tokens": 50}
        )

    def test_first_turn_wait_excludes_child_and_missing_turn(self):
        lines = self.full()[:4]
        lines.append(json.dumps(dict(json.loads(ev("assistant.turn_start", 2)), agentId="worker")))
        self.write(lines)
        [s] = self.run_()
        self.assertIsNone(s["first_turn_wait_ms"])
        with (self.state / "a" / "events.jsonl").open("a", encoding="utf-8") as log:
            log.write(ev("assistant.turn_start", 15))
        [s] = self.run_()
        self.assertEqual(s["first_turn_wait_ms"], 14000)

    def test_missing_usage(self):
        self.write(self.full()[:-1])
        [s] = self.run_()
        self.assertIsNone(s["copilot_usage"])
        self.assertIsNone(s["copilot_nano_aiu"])

    def test_no_user_message_skipped(self):
        self.write([self.start()])
        self.assertEqual(self.run_(), [])


if __name__ == "__main__":
    unittest.main()
