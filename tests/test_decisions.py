import json
import os
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from shadowgauge.core import digest
from shadowgauge.decisions import (
    _new_sessions,
    compare,
    measure,
    native_calls,
    reconstruct,
)


def txt(role, s):
    return {"role": role, "parts": [{"type": "text", "content": s}]}


SYS = json.dumps([{"type": "text", "content": "You are agent."}])
TOOLS = json.dumps(
    [
        {
            "type": "function",
            "name": "read",
            "description": "read file",
            "parameters": {"type": "object", "properties": {"p": {"type": "string"}}},
        }
    ]
)


def span(inp, out, tools=TOOLS, sys=SYS):
    d = {"gen_ai.input.messages": json.dumps(inp), "gen_ai.output.messages": json.dumps(out)}
    if tools is not None:
        d["gen_ai.tool.definitions"] = tools
    if sys is not None:
        d["gen_ai.system_instructions"] = sys
    return d


CALL = {
    "role": "assistant",
    "parts": [
        {"type": "reasoning", "content": "SECRET_THOUGHT"},
        {"type": "tool_call", "id": "t1", "name": "read", "arguments": {"p": "a.py"}},
    ],
}
RESP = {"role": "tool", "parts": [{"type": "tool_call_response", "id": "t1", "response": "CODE"}]}
FINAL = txt("assistant", "FUTURE_ANSWER")


def base():
    spans = {"c1": span([txt("user", "fix bug")], [CALL]), "c2": span([RESP], [FINAL])}
    return [("c1", "A"), ("c2", "A")], spans


def run(events, spans):
    return {c: (r, b, n) for c, r, b, n in reconstruct(events, spans)}


class ReconstructTests(unittest.TestCase):
    def test_two_calls_delta_inputs(self):
        out = run(*base())
        r1, _, _ = out["c1"]
        r2, b2, n2 = out["c2"]
        self.assertEqual((r1, r2), ("ready", "ready"))
        self.assertEqual(b2["mode"], "decision")
        m = b2["messages"]
        self.assertEqual(m[0]["role"], "system")
        self.assertEqual([x["role"] for x in m], ["system", "user", "assistant", "tool"])
        tc = m[2]["tool_calls"][0]
        self.assertEqual((tc["id"], tc["type"], tc["function"]["name"]), ("t1", "function", "read"))
        self.assertEqual(json.loads(tc["function"]["arguments"]), {"p": "a.py"})
        self.assertEqual((m[3]["tool_call_id"], m[3]["content"]), ("t1", "CODE"))
        self.assertEqual(
            b2["tools"][0],
            {
                "type": "function",
                "function": {
                    "name": "read",
                    "description": "read file",
                    "parameters": {"type": "object", "properties": {"p": {"type": "string"}}},
                },
            },
        )
        self.assertIn("FUTURE_ANSWER", json.dumps(n2))

    def test_no_future_or_reasoning_leak(self):
        out = run(*base())
        b1 = json.dumps(out["c1"][1])
        b2 = json.dumps(out["c2"][1])
        for s in ("FUTURE_ANSWER", "CODE", "t1"):
            self.assertNotIn(s, b1)
        self.assertNotIn("SECRET_THOUGHT", b1)
        self.assertNotIn("SECRET_THOUGHT", b2)
        self.assertNotIn("FUTURE_ANSWER", b2)

    def test_other_agent_interleaving(self):
        ev, sp = base()
        sp["b1"] = span([txt("user", "OTHER_AGENT_TASK")], [txt("assistant", "OTHER_REPLY")])
        out = run([ev[0], ("b1", "B"), ev[1]], sp)
        self.assertEqual(out["c2"][0], "ready")
        self.assertNotIn("OTHER", json.dumps(out["c2"][1]))
        self.assertNotIn("fix bug", json.dumps(out["b1"][1]))
        self.assertEqual(len(out["c2"][1]["messages"]), 4)

    def test_missing_tools(self):
        ev, sp = base()
        sp["c1"] = span([txt("user", "fix bug")], [CALL], tools=None)
        r, _, _ = run(ev, sp)["c1"]
        self.assertEqual(r, "missing_tool.definitions")

    def test_no_prior_message(self):
        sp = {"c9": span([], [FINAL])}
        r, _, _ = run([("c9", "A")], sp)["c9"]
        self.assertNotEqual(r, "ready")

    def test_orphan_tool_response_without_history(self):
        sp = {"c9": span([RESP], [FINAL])}
        r, _, _ = run([("c9", "A")], sp)["c9"]
        self.assertNotEqual(r, "ready")

    def test_malformed(self):
        cases = {
            "bad_json": {"gen_ai.input.messages": "{not json", "gen_ai.tool.definitions": TOOLS},
            "bad_parts": span([{"role": "user", "parts": "x"}], [FINAL]),
            "no_role": span([{"parts": []}], [FINAL]),
        }
        ev = [(k, "A" + k) for k in cases] + [("missing_span", "Z")]
        out = run(ev, cases)
        for k, (r, _, _) in out.items():
            self.assertNotEqual(r, "ready", k)
        self.assertIn("missing_span", out)

    def test_yields_every_event_once_in_order(self):
        ev, sp = base()
        self.assertEqual([t[0] for t in reconstruct(ev, sp)], ["c1", "c2"])


class ProviderTests(unittest.TestCase):
    service: ClassVar = {
        "model": "worker",
        "key_env": "TEST_DECISION_TOKEN",
        "timeout": 5,
        "url": "https://worker.example.invalid/v1/chat/completions",
    }

    def setUp(self):
        self.brief = run(*base())["c1"][1]
        self.conn = self.enterContext(patch("http.client.HTTPSConnection")).return_value
        self.key = self.enterContext(
            patch("shadowgauge.provider.api_key", return_value="fixture-value")
        )

    def request(self, message, finish="stop"):
        from shadowgauge.provider import timed_request

        response = self.conn.getresponse.return_value
        response.status = 200
        response.getheader.return_value = None
        response.read.return_value = json.dumps(
            {"choices": [{"message": message, "finish_reason": finish}]}
        ).encode()
        return timed_request(self.service, self.brief)

    def test_only_prefix_and_schema_on_wire(self):
        reply = self.request({"role": "assistant", "content": "result", "reasoning": "private"})
        body = json.loads(self.conn.request.call_args.args[2])
        self.assertEqual(
            body,
            {
                "model": "worker",
                "stream": False,
                "messages": self.brief["messages"],
                "tools": self.brief["tools"],
            },
        )
        self.assertEqual(reply["content"], {"content": "result"})
        self.assertTrue(reply["dispatched"])

    def test_no_key_or_failed_connect_is_not_coverage(self):
        self.key.return_value = None
        self.assertNotIn("dispatched", self.request({}))
        self.conn.request.assert_not_called()
        self.key.return_value = "fixture-value"
        self.conn.request.side_effect = ConnectionResetError
        self.assertNotIn("dispatched", self.request({}))

    def test_timeout_after_dispatch_and_truncated_response(self):
        self.conn.getresponse.side_effect = TimeoutError
        self.assertTrue(self.request({})["dispatched"])
        self.conn.getresponse.side_effect = None
        self.assertEqual(self.request({}, "length")["status"], "output_limit")
        self.assertEqual(
            self.request({"role": "assistant", "content": "fixture-value"})["status"], "invalid"
        )
        self.assertEqual(self.request({"role": "assistant"}, "tool_calls")["status"], "invalid")


class TraceTests(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        from uuid import uuid4

        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.events = self.root / "events.jsonl"
        self.session = str(uuid4())
        self.trace = self.root / "trace.jsonl"
        (self.root / "settings.json").write_text(
            json.dumps(
                {
                    "root": str(self.root),
                    "all_tasks": True,
                    "client": "vscode",
                    "b": {"model": "candidate", "url": "https://example.invalid"},
                }
            )
        )
        self.write(
            self.events,
            [
                {
                    "type": "session.start",
                    "data": {"sessionId": self.session, "context": {"cwd": str(self.root)}},
                }
            ]
            + [{"type": "assistant.message", "data": {"apiCallId": i}} for i in ["c1", "c1", "c2"]],
        )
        self.attrs = [
            dict(
                v,
                **{
                    "gen_ai.operation.name": "chat",
                    "gen_ai.response.id": k,
                    "gen_ai.conversation.id": self.session,
                    "gen_ai.response.model": "native-test",
                },
            )
            for k, v in base()[1].items()
        ]
        self.update()
        self.calls = []

    def write(self, path, rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")

    def update(self):
        self.write(self.trace, [{"attributes": a} for a in reversed(self.attrs)])

    def ask(self, service, req):
        self.calls.append(req["mode"])
        if req["mode"] == "blind":
            return {"status": "ok", "content": "tie", "model": "independent"}
        return {
            "status": "ok",
            "dispatched": True,
            "content": {"role": "assistant", "content": "answer"},
            "model": "candidate",
            "input": 9,
            "output": 8,
        }

    def score(self, send=True, **opts):
        return measure(
            self.root,
            self.root,
            self.session,
            self.trace,
            send=send,
            events=self.events,
            ask=self.ask,
            **opts,
        )

    def test_dry_restart_and_blind_votes(self):
        report = self.score(False)
        self.assertEqual((report["observed"], report["matched"], report["sent"]), (2, 2, 0))
        self.assertFalse((self.root / "decisions.sqlite").exists())
        result = self.score(judge=True)
        self.assertEqual(self.calls, ["decision", "blind"] * 2)
        self.assertEqual(result, self.score(judge=True))
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(result["distinct_reviewer"], {"tie": 2})
        self.assertEqual(result["coverage"], 1)
        self.assertEqual(result["known_worker_tokens"], 34)
        raw = (self.root / "decisions.sqlite").read_bytes() + json.dumps(result).encode()
        for token in (b"FUTURE_ANSWER", b"CODE", b"fix bug", b"SECRET_THOUGHT", b"answer"):
            self.assertNotIn(token, raw)

    def test_unrelated_session_or_operation(self):
        self.attrs[0]["gen_ai.conversation.id"] = "other"
        self.attrs[1]["gen_ai.operation.name"] = "invoke_agent"
        self.update()
        self.assertEqual(self.score()["reasons"], {"missing_span": 2})
        self.assertEqual(self.calls, [])

    def test_missing_then_arriving(self):
        prev = self.attrs.pop(0)
        self.update()
        self.assertEqual(self.score()["reasons"], {"missing_span": 1, "history_gap": 1})
        self.attrs.append(prev)
        self.update()
        self.assertEqual(self.score()["sent"], 2)

    def test_pause_and_resume(self):
        p = self.root / "paused"
        p.touch()
        self.assertEqual(self.score()["sent"], 0)
        p.unlink()
        self.assertEqual(self.score()["sent"], 2)

    def test_rejected_field_and_workspace(self):
        self.attrs[0]["gen_ai.input.messages"] = json.dumps([txt("user", "Bearer " + "x" * 32)])
        self.update()
        self.assertEqual(self.score()["sent"], 0)
        self.session = str(__import__("uuid").uuid4())
        with self.assertRaises(ValueError):
            self.score()

    def test_conflict_and_unfinished_tail(self):
        self.attrs.append(dict(self.attrs[0], changed=True))
        self.update()
        with self.trace.open("ab") as out:
            out.write(b'{"attributes":')
        self.assertEqual(self.score()["sent"], 0)

    def test_attempts_distinct_from_delivery(self):
        responses = iter([{"status": "timeout", "dispatched": True}, {"status": "missing_key"}])
        self.ask = lambda *_: next(responses)
        data = self.score()
        self.assertEqual((data["sent"], data["usable"], data["coverage"]), (1, 0, 0.5))

    def test_unsupported_part_does_not_silently_drop_context(self):
        self.attrs[0]["gen_ai.input.messages"] = json.dumps(
            [{"role": "user", "parts": [{"type": "image"}]}]
        )
        self.update()
        self.assertEqual(self.score()["sent"], 0)

    def uid(self, key):
        return digest(json.dumps([self.session, key, "candidate", "https://example.invalid"]))

    def test_claimed_but_unfinished_row_is_not_resent(self):
        with closing(sqlite3.connect(self.root / "decisions.sqlite")) as db, db:
            db.execute("CREATE TABLE decisions(id TEXT PRIMARY KEY, result TEXT)")
            db.execute("INSERT INTO decisions VALUES (?, NULL)", (self.uid("c1"),))
        r = self.score()
        self.assertEqual((r["sent"], r["reasons"]), (1, {"unfinished": 1}))
        self.assertEqual(self.calls, ["decision"])

    def test_pause_during_run_stops_new_claims(self):
        orig = self.ask

        def pausing(service, req):
            (self.root / "paused").touch()
            return orig(service, req)

        self.ask = pausing
        r = self.score()
        self.assertEqual((r["sent"], r["reasons"], self.calls), (1, {"paused": 1}, ["decision"]))

    def test_sensitive_candidate_not_persisted(self):
        self.ask = lambda s, q: {
            "status": "ok",
            "dispatched": True,
            "model": "candidate",
            "content": {"role": "assistant", "content": "Bearer " + "x" * 32},
        }
        r = self.score()
        self.assertEqual((r["status"], r["usable"], r["exact_proposals"]), ({"sensitive": 2}, 0, 0))
        self.assertNotIn(b"Bearer", (self.root / "decisions.sqlite").read_bytes())

    def test_sensitive_native_output_not_sent(self):
        for a in self.attrs:
            if a["gen_ai.response.id"] == "c2":
                a["gen_ai.output.messages"] = json.dumps([txt("assistant", "Bearer " + "x" * 32)])
        self.update()
        r = self.score()
        self.assertEqual((r["sent"], r["reasons"], self.calls), (1, {"sensitive": 1}, ["decision"]))

    def test_compaction_breaks_replay_but_not_accounting(self):
        rows = [json.loads(x) for x in self.events.read_text().splitlines()]
        rows.insert(-1, {"type": "session.compaction_complete"})
        self.write(self.events, rows)
        report = self.score()
        self.assertEqual(report["reasons"], {"context_changed": 1})
        self.assertEqual(report["coverage"], 0.5)

    def test_only_full_project_sends(self):
        path = self.root / "settings.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), all_tasks=False)))
        self.assertEqual(self.score(False)["ready"], 2)
        with self.assertRaisesRegex(ValueError, "full-project"):
            self.score()
        self.assertEqual(self.calls, [])

    def test_new_sessions_scoped_by_root_and_start(self):
        d = self.root / self.session
        d.mkdir()
        rows = [json.loads(x) for x in self.events.read_text().splitlines()]
        rows[0]["timestamp"] = "2026-01-01T00:00:00Z"
        self.write(d / "events.jsonl", rows)
        self.assertEqual(list(_new_sessions(self.root, self.root, 0)), [self.session])
        self.assertFalse(list(_new_sessions(self.root, self.root.parent, 0)))
        self.assertFalse(list(_new_sessions(self.root, self.root, 9999999999)))
        cutoff = datetime.fromisoformat("2026-01-02T00:00:00Z").timestamp()
        os.utime(d / "events.jsonl", (cutoff + 1, cutoff + 1))
        self.assertFalse(list(_new_sessions(self.root, self.root, cutoff)))
        self.assertEqual(
            list(_new_sessions(self.root, self.root, cutoff, existing=True)), [self.session]
        )
        self.assertFalse(list(_new_sessions(self.root, self.root.parent, cutoff, existing=True)))

    def test_watch_validates_history_before_reusing_a_window(self):
        rows = [json.loads(x) for x in self.events.read_text().splitlines()]
        before, after = "2025-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
        resume = dict(rows[0], type="session.resume", timestamp=before)
        early = dict(rows[1], timestamp=before)
        late = dict(rows[-1], timestamp=after)
        prefix = {}

        def read():
            return native_calls(
                self.events,
                self.session,
                self.root,
                since=datetime.fromisoformat(after).timestamp(),
                prefix=prefix,
            )

        self.write(self.events, [rows[0], resume, early])
        self.assertEqual(read(), [])
        self.assertGreater(prefix["size"], 0)
        self.assertNotIn("apiCallId", str(prefix))
        self.write(self.events, [rows[0], resume, early, late])
        self.assertEqual(read(), [("c2", "")])
        # Rewrites can change scope or move calls across the time boundary.
        early["timestamp"] = after
        self.write(self.events, [rows[0], resume, early, late])
        self.assertEqual(read(), [("c1", ""), ("c2", "")])
        resume["data"] = {"context": {"cwd": str(self.root.parent)}}
        self.write(self.events, [rows[0], resume, early, late])
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "changed workspace"):
                read()
        self.write(self.events, [rows[0], late])
        self.assertEqual(read(), [("c2", "")])

    def test_native_usage_and_cache_are_readable_without_new_requests(self):
        self.attrs[0].update({"gen_ai.usage.input_tokens": 500, "gen_ai.usage.output_tokens": 20})
        self.update()
        first = self.score()
        second = self.score(False)
        self.assertEqual(first, second)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((second["metered_native"], second["known_native_tokens"]), (1, 520))
        self.assertEqual(second["usable_rate"], 1)

    def test_user_opt_out_also_excludes_following_tool_result(self):
        self.attrs[0]["gen_ai.input.messages"] = json.dumps([txt("user", "local only please")])
        self.update()
        self.assertEqual(self.score()["reasons"], {"opt_out": 1, "history_gap": 1})
        self.assertEqual(self.calls, [])

    def test_truncated_native_not_rated(self):
        self.attrs[1]["gen_ai.response.finish_reasons"] = ["length"]
        self.update()
        result = self.score()
        self.assertEqual(result["reasons"], {"incomplete_native": 1})
        self.assertEqual(result["usable_rate"], 0.5)

    def test_cached_outcomes_survive_trace_removal(self):
        self.score(judge=True)
        self.trace.unlink()
        saved = self.score(False)
        self.assertEqual((saved["ready"], saved["usable"], saved["sent"]), (0, 2, 2))
        self.assertEqual(saved["review_calls"], 2)
        self.assertEqual(self.calls, ["decision", "blind"] * 2)

    def test_changed_workspace_resume_is_not_sent(self):
        rows = [json.loads(x) for x in self.events.read_text().splitlines()]
        rows.insert(
            -1, {"type": "session.resume", "data": {"context": {"cwd": str(self.root.parent)}}}
        )
        self.write(self.events, rows)
        with self.assertRaisesRegex(ValueError, "workspace"):
            self.score()
        self.assertEqual(self.calls, [])

    def test_failed_compaction_keeps_history(self):
        rows = [json.loads(x) for x in self.events.read_text().splitlines()]
        rows.insert(-1, {"type": "session.compaction_complete", "data": {"success": False}})
        self.write(self.events, rows)
        self.assertEqual(self.score()["usable"], 2)

    def test_missing_trace(self):
        self.trace.unlink()
        result = self.score(False)
        self.assertFalse(result["trace_available"])
        self.assertIsNone(result["coverage"])
        self.assertEqual(result["reasons"], {"missing_span": 2})

    def test_unknown_worker_does_not_make_reviewer_independent(self):
        self.attrs[0].pop("gen_ai.response.model")
        self.attrs[0]["gen_ai.request.model"] = "alias"
        self.update()
        self.assertEqual(self.score(judge=True)["distinct_reviewer"], {"tie": 1})


REQ_TOOLS = [
    {
        "type": "function",
        "function": {"name": "read", "parameters": {"type": "object", "required": ["p"]}},
    }
]


def call_msg(cid, args):
    raw = args if isinstance(args, str) else json.dumps(args)
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"type": "function", "id": cid, "function": {"name": "read", "arguments": raw}}
        ],
    }


class CompareTests(unittest.TestCase):
    def go(self, native, cand, judge=None, status="ok"):
        self.seen = []
        brief = {
            "mode": "decision",
            "messages": [{"role": "user", "content": "go"}],
            "tools": REQ_TOOLS,
        }

        def ask(service, req):
            self.seen.append(req["mode"])
            return {"status": status, "dispatched": True, "content": cand, "model": "m"}

        return compare(brief, native, {}, judge, ask=ask)

    def test_same_ignores_tool_call_ids(self):
        r = self.go(call_msg("n1", {"p": "a"}), call_msg("z9", {"p": "a"}))
        self.assertIs(r["same"], True)
        self.assertIs(
            self.go(call_msg("n1", {"p": "a"}), call_msg("z9", {"p": "b"}))["same"], False
        )

    def test_invalid_candidates_skip_judge(self):
        native = call_msg("n1", {"p": "a"})
        bad = {
            "unknown_tool": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "x",
                        "function": {"name": "write", "arguments": "{}"},
                    }
                ],
            },
            "missing_required": call_msg("x", {}),
            "bad_json": call_msg("x", "{nope"),
            "not_object": call_msg("x", "[1]"),
            "empty": {"role": "assistant", "content": "  "},
        }
        for name, cand in bad.items():
            with self.subTest(name):
                r = self.go(native, cand, judge={"j": 1})
                self.assertEqual(r["status"], "invalid_proposal")
                self.assertNotIn("same", r)
                self.assertEqual(self.seen, ["decision"])
