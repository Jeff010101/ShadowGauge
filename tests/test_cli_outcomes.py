"""Synthetic Codex and Claude transcripts. No real sessions, models or user data."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadowgauge import cli_outcomes as co
from shadowgauge.core import digest
from shadowgauge.outcome_watch import delegated, record
from shadowgauge.outcomes import summary

S, T = "00000000-0000-4000-8000-000000000001", "turn-1"
TS = "2025-01-01T00:00:%02dZ"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def run_rows(self, client, rows, tail="", since=None):
        path = self.root / "t.jsonl"
        body = "".join(json.dumps(dict(r, timestamp=TS % i)) + "\n" for i, r in enumerate(rows))
        path.write_text(body + tail)
        return co.census(client, path, S, self.ws, since)


class Codex(Base):
    def rows(self, meta=None, usage=((10, 5),), end="task_complete"):
        def ev(t, **k):
            return {"type": "event_msg", "payload": dict(type=t, turn_id=T, **k)}

        out = [
            {
                "type": "session_meta",
                "payload": dict({"id": S, "cwd": str(self.ws)}, **(meta or {})),
            },
            {"type": "turn_context", "payload": {"cwd": str(self.ws), "turn_id": T}},
            ev("task_started"),
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "turn_id": T,
                    "content": "INJECTED_ENV_CONTEXT",
                },
            },
            ev("item_completed", item={"type": "UserMessage", "content": "fix bug"}),
        ]
        out += [
            {
                "type": "token_usage_record",
                "payload": {
                    "turn_id": T,
                    "response_id": "r1",
                    "model": "m",
                    "usage": {"input_tokens": i, "output_tokens": o},
                },
            }
            for i, o in usage
        ]
        return out + [ev(end, last_agent_message="done")]

    def test_only_the_matching_cancelled_prepare_is_ignored(self):
        denied = "MCP tool call cancelled: interactive approval is unavailable in exec mode"
        for key, text, retained in (
            ("1", denied, False),
            ("2", denied, True),
            ("1", "dispatched", True),
        ):
            rows = self.rows()
            rows[-1:-1] = [
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "sg_prepare",
                        "call_id": "1",
                        "arguments": "{}",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": key,
                        "output": [
                            {"type": "input_text", "text": "Output:"},
                            {"type": "input_text", "text": text},
                        ],
                    },
                },
            ]
            (work,) = self.run_rows("codex", rows)
            self.assertEqual("sg_prepare" in work.tools, retained)

    def test_task_answer_and_counters(self):
        (w,) = self.run_rows("codex", self.rows())
        self.assertEqual((w.key, w.task, w.answer, w.gap), (T, "fix bug", "done", ""))
        self.assertNotIn("INJECTED", w.task)  # host-injected context never enters Work
        self.assertEqual(w.counters, {"r1": (10, 5)})
        self.assertFalse(w.counters_incomplete)
        self.assertGreater(w.ended, w.started)
        row = dict(record(w), status="unobserved", settled=w.ended + 2.5)
        score = summary([row], w.ended + 5)
        self.assertEqual(score["usage"]["native"]["input"], 10)
        self.assertEqual(score["post_delivery_ms"], {"measured": 1, "sum": 2500})
        self.assertNotIn(w.task, json.dumps(row))
        self.assertNotIn(w.answer, json.dumps(row))

    def test_counter_regression_marks_incomplete(self):
        (w,) = self.run_rows("codex", self.rows(usage=((10, 5), (10, 3))))
        self.assertTrue(w.counters_incomplete)
        self.assertNotIn("native_usage", record(w))

    def test_abort_is_interrupted_without_answer(self):
        (w,) = self.run_rows("codex", self.rows(end="turn_aborted"))
        self.assertEqual((w.gap, w.answer), ("interrupted", ""))

    def test_identity_and_workspace_boundaries(self):
        for meta in (
            {"parent_thread_id": "p"},
            {"id": "other"},
            {"cwd": str(self.root)},
            {"cwd": "rel"},
        ):
            with self.subTest(meta=meta), self.assertRaises(ValueError):
                self.run_rows("codex", self.rows(meta))
        rows = self.rows()
        rows[3]["payload"]["thread_id"] = "other"
        with self.assertRaises(ValueError):
            self.run_rows("codex", rows)

    def test_partial_last_line_ignored(self):
        (w,) = self.run_rows("codex", self.rows(), tail='{"type": "event_msg"')
        self.assertEqual(w.answer, "done")

    def test_edit_and_steering_stay_with_the_turn(self):
        rows = self.rows()
        rows.insert(
            -1,
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Add File: new.py\n+secret\n*** End Patch",
                },
            },
        )
        rows.insert(
            -1,
            {
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "turn_id": T,
                    "item": {
                        "type": "UserMessage",
                        "content": [{"type": "text", "text": "also test"}],
                    },
                },
            },
        )
        (w,) = self.run_rows("codex", rows)
        self.assertEqual((w.task, w.edits, w.revisions), ("fix bug\nalso test", {"new.py"}, 1))
        self.assertNotIn("secret", repr(w))
        self.assertEqual(self.run_rows("codex", rows, since=w.started + 1), [])

    def test_transcript_requires_single_local_hit(self):
        with mock.patch.object(co, "os") as host:
            host.getenv.return_value = str(self.root)
            for d in ("a", "b"):
                p = self.root / "sessions" / d
                p.mkdir(parents=True)
                (p / f"rollout-x-{S}.jsonl").write_text("")
                if d == "a":
                    self.assertEqual(co.transcript("codex", S).parent.name, "a")
            with self.assertRaises(ValueError):
                co.transcript("codex", S)


class Claude(Base):
    def test_only_an_explicit_pre_dispatch_denial_clears_prepare(self):
        name = "mcp__shadowgauge__sg_prepare"
        denied = f"Claude requested permissions to use {name}, but you haven't granted it yet."
        for result_id, content, retained in (
            ("p", denied, False),
            ("q", denied, True),
            ("p", "error", True),
        ):
            with self.subTest(result_id=result_id, content=content):
                (work,) = self.run_rows(
                    "claude",
                    [
                        self.user("calculate a rate"),
                        self.asst(
                            [
                                {"type": "tool_use", "name": "ToolSearch", "id": "t"},
                                {"type": "tool_use", "name": name, "id": "p"},
                            ],
                            stop="tool_use",
                        ),
                        self.user(
                            [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": result_id,
                                    "is_error": True,
                                    "content": content,
                                }
                            ]
                        ),
                        self.asst([{"type": "text", "text": "42%"}]),
                    ],
                )
                self.assertEqual(work.tools, {name} if retained else set())
                self.assertEqual(work.answer, "42%")

    def test_compaction_summary_is_not_a_second_request(self):
        (unit,) = self.run_rows(
            "claude",
            [
                self.user("fix one bug"),
                dict(self.user("summarized session history", "u2"), isCompactSummary=True),
                self.asst([{"type": "text", "text": "fixed"}]),
            ],
        )
        self.assertEqual((unit.task, unit.answer), ("fix one bug", "fixed"))

    def test_failed_response_and_segmented_answer(self):
        def text(s):
            return [{"type": "text", "text": s}]

        first, failed = self.run_rows(
            "claude",
            [
                self.user("one"),
                self.asst(text("a")),
                self.asst(text("b")),
                self.user("two", "u2"),
                dict(self.asst(text("error")), isApiErrorMessage=True),
            ],
        )
        self.assertEqual(first.answer, "ab")
        self.assertEqual(len(first.calls), 1)
        self.assertEqual((failed.answer, failed.gap), ("", "service_error"))

    def test_reuse_only_an_exact_comparable_cli_receipt(self):
        pair = "a" * 24
        use = {"type": "tool_use", "name": "mcp__shadowgauge__sg_choose", "input": {"pair": pair}}
        (work,) = self.run_rows(
            "claude",
            [
                self.user("q"),
                self.asst([use], stop="tool_use"),
                self.asst([{"type": "text", "text": "done"}]),
            ],
        )
        self.assertEqual(work.actor, "mixed")
        unit = {
            "source": "delegate",
            "task": "q",
            "base": {},
            "a": {"answer": "a"},
            "b": {"answer": "b"},
        }
        proof = {
            "cli_pair": True,
            "kind": "answer",
            "stage": "chosen",
            "alignment": "matched",
            "handoff": "review",
            "decision": "a",
            "a": {"context": "shared_only"},
        }
        db = sqlite3.connect(self.root / "metrics.sqlite")
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE units(id,session,turn,ts,data)")
            db.execute("CREATE TABLE runs(id,ts,data)")
            db.execute(
                "INSERT INTO units VALUES(?,?,?,?,?)",
                (pair, digest(S), T, work.started, json.dumps(unit)),
            )
            db.execute("INSERT INTO runs VALUES(?,?,?)", (pair, work.started, json.dumps(proof)))

        def lookup(sid=S):
            return delegated(self.root, digest(sid), "", work, {}, "claude")

        self.assertEqual(lookup()[2]["parent_vote"], "a")
        self.assertIsNone(lookup("other"))
        with db:
            db.execute("UPDATE runs SET data=?", (json.dumps(dict(proof, alignment="different")),))
        self.assertIsNone(lookup())
        with db:
            db.execute("UPDATE runs SET data=?", (json.dumps(proof),))
        for receipts in (set(), {pair, "another"}, {"different"}):
            work.receipts = receipts
            self.assertIsNone(lookup())

    def user(self, content, uuid="u1", **k):
        return dict(
            {
                "type": "user",
                "sessionId": S,
                "cwd": str(self.ws),
                "uuid": uuid,
                "message": {"content": content},
            },
            **k,
        )

    def asst(self, blocks, out=5, stop="end_turn"):
        return {
            "type": "assistant",
            "sessionId": S,
            "cwd": str(self.ws),
            "message": {
                "id": "m1",
                "model": "m",
                "stop_reason": stop,
                "content": blocks,
                "usage": {
                    "input_tokens": 1,
                    "output_tokens": out,
                    "cache_read_input_tokens": 2,
                    "cache_creation_input_tokens": 3,
                },
            },
        }

    def test_only_prompt_and_final_text(self):
        (w,) = self.run_rows(
            "claude",
            [
                self.user("<meta>SECRET_META</meta>", "u0", isMeta=True),
                self.user("hello"),
                self.asst(
                    [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}],
                    2,
                    "tool_use",
                ),
                self.user([{"type": "tool_result", "content": "TOOL_OUTPUT"}], "u2"),
                self.asst([{"type": "text", "text": "final"}], 4),
            ],
        )
        self.assertEqual((w.task, w.answer), ("hello", "final"))
        self.assertEqual(w.reads, {"a.py"})
        self.assertEqual(w.counters, {"m1": (6, 4)})  # cache tokens are counted as input
        self.assertFalse(w.counters_incomplete)
        self.assertNotIn("SECRET", w.task + w.answer)
        self.assertNotIn("TOOL_OUTPUT", w.task + w.answer)

    def test_counter_regression_marks_incomplete(self):
        (w,) = self.run_rows(
            "claude", [self.user("q"), self.asst([], 5, None), self.asst([], 3, None)]
        )
        self.assertTrue(w.counters_incomplete)
        self.assertNotIn("native_usage", record(w))

    def test_attachment_gap(self):
        (w,) = self.run_rows(
            "claude", [self.user([{"type": "text", "text": "see"}, {"type": "image"}])]
        )
        self.assertEqual((w.task, w.gap), ("see", "attachment"))

    def test_boundaries(self):
        for extra in (
            {"isSidechain": True},
            {"agentId": "a"},
            {"sessionId": "x"},
            {"cwd": str(self.root)},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.run_rows("claude", [self.user("q", **extra)])
        with self.assertRaises(ValueError):
            self.run_rows("claude", [self.user("a"), self.user("b")])  # repeated uuid


if __name__ == "__main__":
    unittest.main()
