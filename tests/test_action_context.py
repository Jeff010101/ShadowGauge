"""Contract tests for shadowgauge.action_context.briefs(events, workspace).

These tests check only observable behaviour: row shape, uniqueness, absence of
raw private text, isolation, time boundaries, opt-out and reproducibility.
They make no assumptions about brief keys or other internal details.
"""

import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from shadowgauge.action_context import briefs
from shadowgauge.core import digest
from shadowgauge.decisions import measure

SECRET_REPLY = "SECRET-ASSISTANT-CONTENT-7f3a"
SECRET_REASONING = "synthetic reasoning marker"
SECRET_OUTPUT = "SECRET-TOOL-OUTPUT-c0de"


def user(text, agent=None):
    ev = {"type": "user.message", "data": {"content": text}}
    if agent is not None:
        ev["agentId"] = agent
    return ev


def assistant(call_id, tools=(), agent=None):
    ev = {
        "type": "assistant.message",
        "data": {
            "apiCallId": call_id,
            "content": SECRET_REPLY,
            "reasoningText": SECRET_REASONING,
            "toolRequests": [
                {"toolCallId": t, "name": "shell", "arguments": {"cmd": "ls"}} for t in tools
            ],
        },
    }
    if agent is not None:
        ev["agentId"] = agent
    return ev


def done(tool_id, success=True):
    return {
        "type": "tool.execution_complete",
        "data": {"toolCallId": tool_id, "success": success, "result": {"content": SECRET_OUTPUT}},
    }


class BriefsContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def rows(self, events):
        return list(briefs(copy.deepcopy(events), self.ws))

    def by_id(self, events):
        return {r[0]: r for r in self.rows(events)}

    def test_row_shape_and_one_row_per_unique_call(self):
        events = [
            assistant("a1"),
            user("hi"),
            assistant("a2", ["t1"]),
            assistant("a2", ["t1"]),
            done("t1"),
        ]
        rows = self.rows(events)
        for row in rows:
            self.assertIsInstance(row, tuple)
            self.assertEqual(len(row), 4)
        self.assertEqual(sorted(r[0] for r in rows), ["a1", "a2"])

    def test_missing_prompt_still_yields_row(self):
        self.assertIn("a1", self.by_id([assistant("a1")]))

    def test_ready_rows_carry_dict_brief(self):
        for call_id, reason, brief, _ in self.rows(
            [user("fix bug"), assistant("a1", ["t1"]), done("t1")]
        ):
            if reason == "ready":
                self.assertIsInstance(brief, dict, call_id)

    def test_private_raw_text_never_leaves(self):
        events = [user("go"), assistant("a1", ["t1"]), done("t1", False), assistant("a2")]
        dumped = json.dumps(self.rows(events), default=repr)
        for secret in (SECRET_REPLY, SECRET_REASONING, SECRET_OUTPUT):
            self.assertNotIn(secret, dumped)

    def test_no_current_or_future_results_in_brief(self):
        base = [user("go"), assistant("a1", ["t1"])]
        ok = base + [done("t1", True), user("later"), assistant("a2")]
        bad = base + [done("t1", False), user("other"), assistant("a3")]
        self.assertEqual(self.by_id(ok)["a1"][2], self.by_id(bad)["a1"][2])

    def test_past_results_may_inform_later_brief_only(self):
        prefix = [user("go"), assistant("a1", ["t1"]), done("t1")]
        alone = self.by_id(prefix + [assistant("a2")])
        extended = self.by_id(prefix + [assistant("a2"), done("x9", False), user("future")])
        self.assertEqual(alone["a2"][2], extended["a2"][2])

    def test_actor_isolation(self):
        quiet = [user("alpha task", agent="A"), assistant("a1", agent="A")]
        noisy = [
            user("alpha task", agent="A"),
            user("beta noise", agent="B"),
            assistant("b1", agent="B"),
            assistant("a1", agent="A"),
        ]
        self.assertEqual(self.by_id(quiet)["a1"][2], self.by_id(noisy)["a1"][2])

    def test_default_actor_is_empty_string(self):
        implicit = self.by_id([user("go"), assistant("a1")])
        explicit = self.by_id([user("go", agent=""), assistant("a1", agent="")])
        self.assertEqual(implicit["a1"][1:3], explicit["a1"][1:3])

    def test_local_only_opt_out(self):
        rows = self.by_id([user("local only"), assistant("a1", ["t1"]), done("t1")])
        _, reason, brief, _ = rows["a1"]
        self.assertNotEqual(reason, "ready")
        self.assertFalse(brief)

    def test_reproducible_and_input_untouched(self):
        events = [user("go"), assistant("a1", ["t1"]), done("t1")]
        snapshot = copy.deepcopy(events)
        first = list(briefs(events, self.ws))
        self.assertEqual(events, snapshot)
        self.assertEqual(first, list(briefs(events, self.ws)))

    def test_wrapped_child_exposes_only_task(self):
        from shadowgauge.shadow_agent import CONTRACT

        action = user(
            CONTRACT
            + json.dumps(
                {"mode": "unit", "task": "check edits", "sources": {"a.py": "private-body"}}
            ),
            "A",
        )
        follow_up = user("check other project tests")
        r = self.by_id([user("start"), action, follow_up, assistant("child", agent="A")])
        self.assertEqual(r["child"][1], "ready")
        self.assertIn("check edits", json.dumps(r["child"][2]))
        self.assertNotIn("private-body", json.dumps(r["child"][2]))
        self.assertNotIn("other project", json.dumps(r["child"][2]))

    def test_wrapped_child_cannot_override_opt_out(self):
        from shadowgauge.shadow_agent import CONTRACT

        for wrapper in (
            CONTRACT + "{",
            CONTRACT + json.dumps({"mode": "unit", "task": "local only"}),
        ):
            self.assertIsNone(
                self.by_id([user(wrapper, "A"), assistant("child", agent="A")])["child"][2]
            )
        self.assertIsNone(
            self.by_id([user("local only"), user("run test", "A"), assistant("child", agent="A")])[
                "child"
            ][2]
        )

    def test_lazy_iterator(self):
        it = briefs(iter([assistant("a1")]), self.ws)
        self.assertIs(iter(it), it)

    def test_only_new_tasks_in_an_already_open_chat(self):
        rows = list(
            briefs(
                [
                    user("started earlier", agent="old"),
                    user("new request"),
                    assistant("1", agent="old"),
                    user("new subtask", agent="new"),
                    assistant("2", agent="new"),
                ],
                self.ws,
                require_parent=True,
            )
        )
        self.assertEqual([row[1] for row in rows], ["missing_parent_task", "ready"])

    def test_nested_checkout_uses_most_specific_root(self):
        nested = self.ws / "another-checkout"
        nested.mkdir()
        msg = assistant("1", ["t1"])
        msg["data"]["toolRequests"][0]["arguments"] = {"path": str(nested / "x.py")}
        rows = list(briefs([user("go"), msg, assistant("2")], self.ws, (nested,)))
        sent = json.dumps(rows[1][2])
        self.assertIn("x.py", sent)
        self.assertNotIn("another-checkout", sent)


B = {"model": "candidate", "url": "https://example.invalid"}


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.session = str(uuid4())
        self.events = self.root / "events.jsonl"
        (self.root / "app.py").write_text("x = 1\n")
        (self.root / "settings.json").write_text(
            json.dumps({"root": str(self.root), "all_tasks": True, "client": "vscode", "b": B})
        )
        view = {"name": "view", "arguments": {"path": "app.py"}}
        rows = [
            {
                "type": "session.start",
                "data": {"sessionId": self.session, "context": {"cwd": str(self.root)}},
            },
            {"type": "user.message", "data": {"content": "Fix the parser bug"}},
            {
                "type": "assistant.message",
                "data": {"apiCallId": "c1", "toolRequests": [dict(view, toolCallId="t1")]},
            },
            {"type": "tool.execution_complete", "data": {"toolCallId": "t1", "success": True}},
            {
                "type": "assistant.message",
                "data": {"apiCallId": "c2", "toolRequests": [dict(view, toolCallId="t2")]},
            },
            {"type": "assistant.message", "data": {"apiCallId": "c3", "content": "Done."}},
        ]
        self.events.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
        self.enterContext(patch("shadowgauge.observe._linked_worktrees", return_value=()))
        self.calls = []
        self.reply = {
            "status": "ok",
            "dispatched": True,
            "model": "candidate",
            "content": {"content": json.dumps({"next": "inspect", "detail": "read"})},
        }

    def ask(self, service, req):
        self.calls.append(req["mode"])
        return dict(self.reply)

    def score(self, send=True, trace=None, **opts):
        return measure(
            self.root,
            self.root,
            self.session,
            trace,
            send=send,
            events=self.events,
            ask=self.ask,
            **opts,
        )

    def ids(self):
        with closing(sqlite3.connect(self.root / "decisions.sqlite")) as db:
            return {r[0] for r in db.execute("SELECT id FROM decisions")}

    def uid(self, key, *extra):
        return digest(json.dumps([self.session, key, B["model"], B["url"], *extra]))

    def test_no_duplicate_after_restart(self):
        first = self.score()
        self.assertEqual((first["observed"], first["ready"], first["sent"]), (3, 3, 3))
        self.assertEqual(first, self.score())
        self.assertEqual(first, self.score(False))
        self.assertEqual(self.calls, ["decision"] * 3)

    def test_worktree_discovery_requires_installed_permission(self):
        with patch("shadowgauge.observe._linked_worktrees", return_value=()) as discover:
            self.score()
            discover.assert_not_called()
            settings = self.root / "settings.json"
            settings.write_text(
                json.dumps(dict(json.loads(settings.read_text()), include_worktrees=True))
            )
            self.score(False)
            discover.assert_called_once_with(self.root)

    def test_reduced_and_exact_are_separate(self):
        report = self.score()
        self.assertEqual(report["context"], "task")
        for field in ("exact_proposals", "offline_verdicts", "matched", "trace_available"):
            self.assertNotIn(field, report)
        self.assertEqual(self.ids(), {self.uid(k, "task-context") for k in ("c1", "c2", "c3")})
        full = self.score(trace=self.root / "absent.jsonl")
        self.assertEqual((full["context"], full["sent"]), ("trace", 0))
        self.assertEqual(full["reasons"], {"missing_span": 3})
        self.assertNotIn(self.uid("c1"), self.ids())
        with self.assertRaises(ValueError):
            self.score(judge=True)
        with self.assertRaises(ValueError):
            self.score(trace=self.root / "absent.jsonl", since=0)
        self.assertEqual(self.calls, ["decision"] * 3)

    def test_action_baseline(self):
        r = self.score()
        self.assertEqual((r["usable"], r["action_matches"], r["distinct_inputs"]), (3, 2, 3))
        self.assertEqual((r["baseline_observed"], r["baseline_matches"]), (2, 1))
        self.assertEqual(r["candidate_matches_with_baseline"], 1)
        self.assertEqual(r["native_actions"], {"inspect": 2, "answer": 1})
        self.assertEqual(r["candidate_actions"], {"inspect": 3})

    def test_live_counts_export_distinct_calls_without_any_delegation(self):
        from shadowgauge.contribution import contribute, pool

        path = self.root / "settings.json"
        cfg = dict(json.loads(path.read_text()), unified=True, since=1)
        path.write_text(json.dumps(cfg))
        self.score(False)
        with self.assertRaises(ValueError):
            contribute(self.root, cfg)
        with self.events.open("a") as f:
            f.write(json.dumps(user("local only")) + "\n")
            f.write(json.dumps(assistant("blocked")) + "\n")
        self.score(live=True)
        old = contribute(self.root, cfg)
        self.score(live=True)
        new = contribute(self.root, cfg)
        for value in (self.session, B["url"], "app.py", "Fix the parser", "blocked"):
            self.assertNotIn(value, new.read_text())
        self.assertEqual(self.calls, ["decision"] * 3)
        self.assertEqual(json.loads(new.read_text())["version"], 2)
        counts = pool([old, new, old])[0]["counts"]
        self.assertEqual(counts["observed"], 0)
        self.assertEqual((counts["action_observed"], counts["action_parent"]), (4, 4))
        self.assertEqual(
            (counts["action_sent"], counts["action_usable"], counts["action_agreed"]), (3, 3, 2)
        )
        with self.assertRaises(ValueError):
            contribute(self.root, dict(cfg, since=2))

    def test_replay_and_paused_observers_do_not_create_live_contributions(self):
        from shadowgauge.contribution import _action_counts

        path = self.root / "settings.json"
        cfg = dict(json.loads(path.read_text()), unified=True, since=1)
        path.write_text(json.dumps(cfg))
        self.score()
        (self.root / "paused").touch()
        self.score(live=True)
        self.assertEqual(_action_counts(self.root, cfg), {})

    def test_failed_send(self):
        self.reply = {"status": "missing_key"}
        r = self.score()
        self.assertEqual((r["sent"], r["usable"], r["coverage"]), (0, 0, 0))
        self.assertEqual(r["status"], {"missing_key": 3})
        self.reply = {"status": "timeout", "dispatched": True}
        self.assertEqual(self.score()["sent"], 0)
        self.assertEqual(len(self.calls), 3)

    def test_invalid_candidate_not_usable(self):
        self.reply["content"] = {"content": json.dumps({"next": "dance", "detail": "x"})}
        r = self.score()
        self.assertEqual((r["sent"], r["usable"]), (3, 0))
        self.assertEqual(r["status"], {"invalid_proposal": 3})

    def test_pause(self):
        (self.root / "paused").touch()
        r = self.score()
        self.assertEqual((r["sent"], r["reasons"], self.calls), (0, {"paused": 3}, []))
        (self.root / "paused").unlink()
        self.assertEqual(self.score()["sent"], 3)

    def test_pause_during_run_stops_new_claims(self):
        def pausing(service, req):
            (self.root / "paused").touch()
            return self.ask(service, req)

        r = measure(
            self.root, self.root, self.session, None, send=True, events=self.events, ask=pausing
        )
        self.assertEqual((r["sent"], r["reasons"], self.calls), (1, {"paused": 2}, ["decision"]))


if __name__ == "__main__":
    unittest.main()
