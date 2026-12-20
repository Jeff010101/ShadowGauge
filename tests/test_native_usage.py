import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge import native_usage as nu

SID, AG, PAIR, OTHER = "s1", "a1", "ab" * 12, "cd" * 16
U = {
    "input_tokens": 3,
    "cache_read_input_tokens": 2,
    "cache_creation_input_tokens": 1,
    "output_tokens": 4,
}


class UsageCase(unittest.TestCase):
    def write(self, rows):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
        return path


def msg(mid, blocks, model="m1", usage=U, sid=SID, agent=AG):
    return {
        "type": "assistant",
        "sessionId": sid,
        "agentId": agent,
        "message": {"id": mid, "model": model, "usage": usage, "content": blocks},
    }


TOOL = {"type": "tool_use", "name": "mcp__shadowgauge__sg_worker", "input": {"ref": PAIR}}
DONE = {"type": "text", "text": f" {PAIR}\n"}


class Claude(UsageCase):
    def run_(self, *rows):
        return nu._claude(self.write([{"type": "user"}, *rows]), SID, AG, PAIR)

    def test_dedupe_and_mixed_models(self):
        r = self.run_(msg("x", [TOOL]), msg("x", [TOOL]), msg("y", [DONE], "m2"))
        self.assertEqual((r["usage_calls"], r["input"], r["output"]), (2, 12, 8))
        self.assertEqual((r["cache_read"], r["cache_write"]), (4, 2))
        self.assertEqual((r["model"], r["models"]), ("m2", ["m1", "m2"]))

    def test_resumed_agent_and_growing_output(self):
        r = self.run_(
            msg("old", [TOOL, DONE]),
            {"type": "user", "message": {"content": "new request"}},
            msg("x", [TOOL]),
            {"type": "user", "message": {"content": [{"type": "tool_result"}]}},
            msg("x", [DONE], usage={**U, "output_tokens": 5}),
        )
        self.assertEqual((r["usage_calls"], r["input"], r["output"]), (1, 6, 5))

    def test_only_successful_extra_tools_before_submission_count(self):
        def read(name, ref, error=False):
            call = msg("call", [{"type": "tool_use", "name": name, "id": "read"}])
            reply = {"type": "tool_result", "tool_use_id": ref, "is_error": error}
            return call, {"type": "user", "message": {"content": [reply]}}

        submit = msg("submit", [TOOL])
        done = msg("done", [DONE])
        self.assertTrue(self.run_(*read("Read", "read"), submit, done)["extra_sources"])
        incomplete = msg("submit", [TOOL], usage=None)
        self.assertEqual(
            self.run_(*read("Read", "read"), incomplete, done), {"extra_sources": True}
        )
        self.assertIsNone(self.run_(*read("Read", "read", True), incomplete, done))
        self.assertIsNone(
            self.run_(*read("Read", "read"), incomplete, msg("x", [DONE], sid="other"))
        )
        for rows in (
            (*read("Read", "read", True), submit, done),
            (*read("ToolSearch", "read"), submit, done),
            (*read("Read", "other"), submit, done),
            (submit, *read("Read", "read"), done),
            (*read("Read", "read"), {"type": "user", "message": {"content": "new"}}, submit, done),
        ):
            self.assertNotIn("extra_sources", self.run_(*rows))

    def test_claude_page_read_is_not_a_submission(self):
        page = msg("page", [dict(TOOL, input={"ref": PAIR, "part": "2"})])
        self.assertIsNone(self.run_(page, msg("done", [DONE])))
        self.assertEqual(
            self.run_(page, msg("submit", [TOOL]), msg("done", [DONE]))["usage_calls"], 3
        )

    def test_mismatched_duplicate(self):
        self.assertIsNone(
            self.run_(msg("x", [TOOL]), msg("x", [DONE], usage={**U, "output_tokens": 3}))
        )

    def test_missing_and_numeric_types(self):
        for bad in (
            {k: v for k, v in U.items() if k != "output_tokens"},
            {**U, "input_tokens": 3.0},
            {**U, "input_tokens": True},
            {**U, "input_tokens": -1},
            None,
        ):
            self.assertIsNone(self.run_(msg("x", [TOOL, DONE], usage=bad)))

    def test_model_incomplete(self):
        r = self.run_(msg("x", [TOOL, DONE], model=None))
        self.assertTrue(r["model_incomplete"])
        self.assertNotIn("model", r)

    def test_incomplete(self):
        self.assertIsNone(self.run_(msg("x", [TOOL])))
        self.assertIsNone(self.run_(msg("x", [DONE])))
        self.assertIsNone(self.run_(msg("x", [TOOL, DONE, {"type": "text", "text": "more"}])))

    def test_cross_agent_and_foreign_refs(self):
        self.assertIsNone(self.run_(msg("x", [TOOL, DONE], agent="a2")))
        self.assertIsNone(self.run_(msg("x", [TOOL, DONE], sid="s2")))
        bad = {**TOOL, "input": {"ref": "nothex"}}
        self.assertIsNone(self.run_(msg("x", [bad, TOOL, DONE])))
        ok = {**TOOL, "input": {"ref": OTHER}}
        self.assertEqual(self.run_(msg("x", [ok, TOOL, DONE]))["usage_calls"], 1)


def head(agent=AG, parent=SID):
    return {
        "type": "session_meta",
        "payload": {"id": agent, "session_id": SID, "parent_thread_id": parent},
    }


def ev(kind, **p):
    return {"type": kind, "payload": p}


def tok(i, o, total=None, thread=AG, turn="t1", delta=None, **extra):
    usage = dict(
        input_tokens=i, output_tokens=o, total_tokens=i + o if total is None else total, **extra
    )
    return ev(
        "token_usage_record",
        turn_id=turn,
        thread_id=thread,
        session_id=SID,
        usage=delta or usage,
        turn_token_usage=usage,
    )


START = ev("event_msg", type="task_started", turn_id="t1")
CALL = ev(
    "response_item",
    type="function_call",
    namespace="mcp__shadowgauge",
    name="sg_worker",
    arguments=json.dumps({"ref": PAIR}),
)
END = ev("event_msg", type="task_complete", turn_id="t1", last_agent_message=PAIR + "\n")


class Codex(UsageCase):
    def run_(self, *rows, header=None):
        return nu._codex(self.write([header or head(), *rows]), SID, AG, PAIR)

    def test_failed_turn_requires_one_consistent_worker_without_a_submission(self):
        def failed(*items):
            return nu._codex(self.write([head(), START, *items]), SID, AG, None)

        self.assertEqual(failed(tok(0, 0)), {"observed_tokens": 0, "token_source": "codex_turn"})
        self.assertEqual(
            failed(tok(5, 2), tok(8, 4, delta={"input_tokens": 3, "output_tokens": 2}))[
                "observed_tokens"
            ],
            12,
        )
        for records in (
            [],
            [tok(1, 1, total=1)],
            [tok(1, 1, total=1), tok(2, 2, delta={"input_tokens": 1, "output_tokens": 1})],
            [tok(1, 0, total=True), tok(2, 1, delta={"input_tokens": 1, "output_tokens": 1})],
            [tok(1, 1), START, tok(2, 3)],
            [tok(1, 1, thread="foreign")],
            [tok(2, 2), tok(2, 2)],
            [CALL, tok(3, 4), END],
        ):
            self.assertIsNone(failed(*records))

        first = tok(1, 1)
        del first["payload"]["turn_token_usage"]["total_tokens"]
        self.assertEqual(
            failed(first, tok(2, 2, delta={"input_tokens": 1, "output_tokens": 1}))[
                "observed_tokens"
            ],
            4,
        )

    def test_final_record_of_turn_only(self):
        r = self.run_(
            START,
            CALL,
            tok(1, 1),
            tok(10, 5, delta={"input_tokens": 9, "output_tokens": 4}, cached_input_tokens=4),
            END,
        )
        self.assertEqual(
            r,
            {
                "input": 10,
                "output": 5,
                "cache_read": 4,
                "usage_source": "codex_turn",
                "usage_calls": 2,
            },
        )

    def test_missing_delta_or_double_delivery(self):
        self.assertIsNone(self.run_(START, CALL, tok(1, 1), tok(10, 5), END))
        self.assertIsNone(self.run_(START, CALL, tok(10, 5), tok(10, 5), END))

    def test_paged_read_is_not_a_submission(self):
        page = ev(
            "response_item",
            type="function_call",
            namespace="mcp__shadowgauge",
            name="sg_worker",
            arguments=json.dumps({"ref": PAIR, "part": "2"}),
        )
        self.assertIsNone(self.run_(START, page, tok(10, 5), END))
        self.assertEqual(self.run_(START, page, CALL, tok(10, 5), END)["input"], 10)

        def failed(*items):
            usage = [tok(5, 2), tok(8, 4, delta={"input_tokens": 3, "output_tokens": 2})]
            return nu._codex(self.write([head(), START, *items, *usage]), SID, AG, None)

        self.assertEqual(failed(page), {"observed_tokens": 12, "token_source": "codex_turn"})
        self.assertIsNone(failed(page, CALL))

    def test_successful_execution_before_submission_is_extra_context(self):
        def shell(code):
            return ev(
                "event_msg", type="exec_command_end", turn_id="t1", call_id="shell", exit_code=code
            )

        self.assertTrue(self.run_(START, shell(0), CALL, tok(10, 5), END)["extra_sources"])
        for records in (
            [],
            [tok(5, 1, total=5)],
            [tok(2, 1), tok(2, 1)],
            [tok(1, 1, delta={"input_tokens": -1})],
        ):
            self.assertEqual(
                self.run_(START, *records, shell(0), CALL, END), {"extra_sources": True}
            )
            self.assertIsNone(self.run_(START, *records, shell(1), CALL, END))
        self.assertIsNone(self.run_(START, shell(0), CALL, tok(1, 1, thread="other"), END))
        for rows in ((shell(1), CALL), (shell(0), START, CALL), (CALL, shell(0))):
            self.assertNotIn("extra_sources", self.run_(START, *rows, tok(10, 5), END))

    def test_new_turn_resets(self):
        self.assertIsNone(self.run_(START, CALL, tok(10, 5), START, END))

    def test_mismatched_total_and_numeric_types(self):
        self.assertIsNone(self.run_(START, CALL, tok(10, 5, total=99), END))
        self.assertIsNone(self.run_(START, CALL, tok(10.0, 5, total=15), END))
        r = self.run_(START, CALL, tok(10, 5, cached_input_tokens=1.5), END)
        self.assertNotIn("cache_read", r)

    def test_incomplete_or_missing(self):
        self.assertIsNone(self.run_(START, CALL, tok(10, 5)))
        self.assertIsNone(self.run_(START, CALL, END))
        self.assertIsNone(self.run_(START, tok(10, 5), END))

    def test_cross_agent(self):
        self.assertIsNone(self.run_(START, CALL, tok(10, 5, thread="a2"), END))
        self.assertIsNone(self.run_(START, CALL, tok(10, 5), END, header=head(agent="a2")))
        self.assertIsNone(self.run_(START, CALL, tok(10, 5), END, header=head(parent="p")))


if __name__ == "__main__":
    unittest.main()
