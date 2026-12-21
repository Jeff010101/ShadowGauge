import copy
import unittest
from typing import ClassVar
from unittest import mock

from shadowgauge.handoff import match
from shadowgauge.shadow_agent import agent, step


class StepTests(unittest.TestCase):
    def setUp(self):
        self.base = {"a.py": "x = 1\n", "b.py": "y = 2\n", "new.py": None, "test_a.py": None}
        self.frozen = copy.deepcopy(self.base)
        self.state = {}

    def run_step(self, action, state=None, base=None):
        return step(
            self.base if base is None else base, self.state if state is None else state, action
        )

    def test_read_only_advice_never_delivers_edits(self):
        files = {"a.py": "x = 2\n"}
        for action in ("test", "finish"):
            with self.assertRaisesRegex(ValueError, "read-only"):
                step(self.base, {}, {"action": action, "files": files}, task="Read-only review")
        with self.assertRaisesRegex(ValueError, "read-only"):
            step(
                self.base,
                {"overlay": files},
                {"action": "finish", "answer": "Advice only"},
                task="Read-only review",
            )

    def test_read_and_search_return_none_and_record_history(self):
        self.assertIsNone(self.run_step({"action": "read", "paths": ["a.py"]}))
        self.assertIsNone(self.run_step({"action": "search", "query": "x"}))
        self.assertIn("overlay", self.state)
        self.assertEqual([h["action"] for h in self.state["history"]], ["read", "search"])
        self.assertEqual(self.state["history"][-1]["query"], "x")

    def test_test_action_uses_overlay_and_returns_feedback(self):
        files = {"a.py": "x = 3\n", "test_a.py": "import unittest\n"}
        with mock.patch("shadowgauge.shadow_agent.check", return_value="fail") as chk:
            self.assertIsNone(self.run_step({"action": "test", "files": files}))
        sent = chk.call_args[0][0]
        self.assertEqual(sent["a.py"], "x = 3\n")
        self.assertEqual(sent["b.py"], self.frozen["b.py"])
        self.assertEqual(self.state["history"][-1]["result"], "fail")

    def test_environments_are_isolated(self):
        other = {}
        with mock.patch("shadowgauge.shadow_agent.check", return_value="pass") as chk:
            self.run_step({"action": "test", "files": {"a.py": "x = 9\n"}})
            self.run_step({"action": "test", "files": {"b.py": "y = 9\n"}}, state=other)
        self.assertEqual(chk.call_args[0][0]["a.py"], self.frozen["a.py"])
        self.assertEqual(other["overlay"], {"b.py": "y = 9\n"})
        self.assertNotIn("b.py", self.state["overlay"])
        self.assertEqual(self.base, self.frozen)

    def test_finish_returns_files_and_answer(self):
        out = self.run_step({"action": "finish", "files": {"a.py": "x = 2\n"}, "answer": "done"})
        self.assertEqual(out, {"files": {"a.py": "x = 2\n"}, "answer": "done"})
        self.assertEqual(self.base, self.frozen)

    def test_staged_patch_keeps_requested_report_without_bypassing_content_checks(self):
        files = {"a.py": "x = 3\n"}
        self.run_step({"action": "stage", "files": files})
        with self.assertRaisesRegex(ValueError, "invalid action"):
            self.run_step({"action": "finish", "answer": "secret=0123456789"})
        report = "Covered both paths. Integration checks were not run."
        proposal = self.run_step({"action": "finish", "answer": report})
        self.assertEqual(proposal, {"files": files, "answer": report})

    def test_finish_advice_with_empty_files(self):
        out = self.run_step({"action": "finish", "files": {}, "answer": "advice"})
        self.assertEqual(out, {"files": {}, "answer": "advice"})

    def test_new_file_allowed_only_when_in_base_with_none(self):
        out = self.run_step({"action": "finish", "files": {"new.py": "z = 1\n"}, "answer": "ok"})
        self.assertEqual(out["files"], {"new.py": "z = 1\n"})
        for path in ("other.py", "../a.py", "/etc/passwd", "sub/new.py"):
            with self.assertRaises(ValueError, msg=path):
                self.run_step({"action": "finish", "files": {path: "x"}, "answer": "a"}, state={})

    def test_read_outside_scope_rejected(self):
        for path in ("missing.py", "../a.py", "/etc/passwd"):
            with self.assertRaises(ValueError, msg=path):
                self.run_step({"action": "read", "paths": [path]}, state={})

    def test_unavailable_read_keeps_only_the_frozen_files_and_allows_completion(self):
        read = {"action": "read", "paths": ["a.py", "pyproject.toml", "a.py"]}
        finish = {"action": "finish", "files": {"a.py": "x = 2\n"}}

        def respond(_, brief):
            if not brief["history"]:
                return {"status": "ok", "content": read}
            result = brief["history"][-1]["result"]
            self.assertEqual(result["sources"], {"a.py": self.base["a.py"]})
            self.assertNotIn("pyproject.toml", str(result))
            return {"status": "ok", "content": finish}

        cfg = {"unified": True, "b": {"timeout": 30}}
        delivered = agent(cfg, "Edit", self.base, 0, lambda: True, respond)
        self.assertEqual(delivered["calls"], 2)
        self.assertEqual(delivered["content"]["files"], finish["files"])
        self.assertEqual(self.base, self.frozen)
        step(self.base, self.state, read, feedback=True)
        with self.assertRaisesRegex(ValueError, "repeated action"):
            step(self.base, self.state, read, feedback=True)

    def test_test_action_outside_scope_rejected_without_check(self):
        with mock.patch("shadowgauge.shadow_agent.check") as chk, self.assertRaises(ValueError):
            self.run_step({"action": "test", "files": {"evil.py": "x"}})
        chk.assert_not_called()

    def test_stage_keeps_complete_files_private_until_finish(self):
        first = {"action": "stage", "files": {"new.py": "z = 1\n"}}
        second = {"action": "stage", "files": {"new.py": [{"old": "1", "new": "2"}]}}
        with mock.patch("shadowgauge.shadow_agent.check") as check:
            self.assertIsNone(self.run_step(first))
            self.assertIsNone(self.run_step(second))
            with self.assertRaisesRegex(ValueError, "repeated action"):
                self.run_step(second)
            self.assertNotIn("z = ", str(self.state["history"]))
            out = self.run_step({"action": "finish", "files": {"a.py": "x = 2\n"}})
        check.assert_not_called()
        self.assertEqual(out["files"], {"new.py": "z = 2\n", "a.py": "x = 2\n"})
        self.assertEqual(self.base, self.frozen)

    def test_stage_cannot_publish_scratch_or_bypass_validation(self):
        for files in ({}, {"test_other.py": "pass"}, {"a.py": "x\0"}):
            with self.assertRaises(ValueError):
                self.run_step({"action": "stage", "files": files})
        with self.assertRaisesRegex(ValueError, "read-only"):
            step(
                self.base, self.state, {"action": "stage", "files": {"a.py": "x"}}, task="Read-only"
            )
        self.assertEqual(self.state["overlay"], {})

    def test_failed_api_finish_does_not_publish_a_staged_subset(self):
        ask = mock.Mock(
            side_effect=[
                {"status": "ok", "content": {"action": "stage", "files": {"new.py": "private"}}},
                {"status": "invalid", "format_reason": "invalid_json"},
            ]
        )
        cfg = {"unified": True, "b": {"timeout": 30}}
        result = agent(cfg, "Edit", self.base, 0, lambda: True, ask)
        self.assertEqual(ask.call_args.args[1]["changes"], {"new.py": "private"})
        self.assertEqual(result["status"], "invalid")
        self.assertNotIn("content", result)
        self.assertNotIn("private", str(result))

    def test_scratch_test_is_private_to_one_check(self):
        name = "tests/helper_test.py"
        with mock.patch("shadowgauge.shadow_agent.check", return_value="pass") as check:
            self.run_step({"action": "test", "files": {name: "pass"}})
            self.assertIn(name, check.call_args.args[0])
            self.run_step({"action": "test", "files": {"a.py": "x=5"}})
            self.assertNotIn(name, check.call_args.args[0])
        for action in (
            {"action": "read", "paths": [name]},
            {"action": "finish", "files": {name: ""}},
        ):
            with self.assertRaisesRegex(ValueError, "outside snapshot"):
                self.run_step(action)
        for path in ["../test.py", "/test.py", "C:/test.py", "t/test.txt", "t.test.py"]:
            with self.assertRaisesRegex(ValueError, "outside snapshot"):
                self.run_step({"action": "test", "files": {path: "pass"}})
        self.assertEqual(self.base, self.frozen)

    def test_repeated_action_rejected(self):
        action = {"action": "search", "query": "x"}
        self.run_step(action)
        with self.assertRaises(ValueError):
            self.run_step(dict(action))

    def test_repeat_is_relative_to_current_virtual_files(self):
        action = {"action": "search", "query": "changed"}
        self.run_step(action)
        self.assertEqual(self.state["history"][-1]["result"]["a.py"], [])
        with mock.patch("shadowgauge.shadow_agent.check", return_value={}):
            self.run_step({"action": "test", "files": {"a.py": "changed"}})
        self.run_step(action)
        self.assertEqual(self.state["history"][-1]["result"]["a.py"], [1])
        with self.assertRaisesRegex(ValueError, "repeated action"):
            self.run_step(action)

    def test_same_test_does_not_run_twice_after_its_own_edit(self):
        action = {"action": "test", "files": {"a.py": "x = 3\n"}}
        with mock.patch("shadowgauge.shadow_agent.check", return_value={}) as check:
            self.run_step(action)
            with self.assertRaisesRegex(ValueError, "repeated action"):
                self.run_step(copy.deepcopy(action))
        check.assert_called_once()
        self.assertEqual(self.state["repeated_action"], "test")

    def test_repeated_invalid_edit_keeps_both_labels_without_text(self):
        bad = {"action": "finish", "files": {"a.py": [{"old": "missing", "new": "private"}]}}
        ask = mock.Mock(return_value={"status": "ok", "content": bad})
        result = agent(
            {"b": {"timeout": 30}, "unified": True}, "Fix", self.base, 0, lambda: True, ask
        )
        self.assertEqual((result["calls"], result["format_reason"]), (2, "repeated_action"))
        self.assertEqual(
            (result["anchor_error"], result["repeated_action"]), ("missing_anchor", "finish")
        )
        self.assertNotIn("private", str(result))

    def test_anchor_feedback_is_atomic_and_handles_overlapping_matches(self):
        base = {"x": "one", "y": "aaa"}
        action = {
            "action": "finish",
            "files": {"x": "updated", "y": [{"old": "aa", "new": "private"}]},
        }
        self.assertIsNone(step(base, self.state, action, feedback=True))
        self.assertEqual(self.state["overlay"], {})
        feedback = self.state["history"][-1]["result"]
        self.assertEqual(
            (feedback["reason"], feedback["path"], feedback["edit_number"]),
            ("ambiguous_anchor", "y", 1),
        )
        self.assertNotIn("private", str(self.state))
        with self.assertRaisesRegex(ValueError, "repeated action"):
            step(base, self.state, action, feedback=True)
        action["files"]["y"][0]["old"] = "missing"
        with self.assertRaisesRegex(ValueError, "nonunique"):
            step(base, self.state, action, feedback=True)

    def test_corrected_anchor_counts_both_calls_and_only_the_final_edits(self):
        bad = {
            "action": "finish",
            "files": {"a.py": [{"old": "x", "new": "z"}, {"old": "x", "new": "w"}]},
        }
        good = {"action": "finish", "files": {"a.py": "fixed"}}
        ask = mock.Mock(
            side_effect=[
                {"status": "ok", "input": 10, "output": 2, "content": x} for x in (bad, good)
            ]
        )
        result = agent(
            {"b": {"timeout": 30}, "unified": True}, "Fix", self.base, 0, lambda: True, ask
        )
        feedback = ask.call_args.args[1]["history"][-1]["result"]
        self.assertEqual((feedback["reason"], feedback["edit_number"]), ("missing_anchor", 2))
        self.assertEqual(result["format_recovered"], "missing_anchor")
        self.assertEqual(result["content"]["files"], {"a.py": "fixed"})
        self.assertEqual((result["calls"], result["input"], result["output"]), (2, 20, 4))
        self.assertEqual(self.base, self.frozen)

    def test_invalid_actions_rejected(self):
        bad = [
            {},
            {"action": "shell", "cmd": "ls"},
            {"action": "read", "paths": "a.py"},
            {"action": "read", "paths": [1]},
            {"action": "search", "query": 5},
            {"action": "test", "files": []},
            {"action": "test", "files": {"a.py": 1}},
            {"action": "finish", "files": {}, "answer": "  "},
            {"action": "finish", "answer": 3},
            None,
            [],
            "read",
        ]
        for action in bad:
            with self.assertRaises(ValueError, msg=repr(action)):
                self.run_step(action, state={})


class MatchTests(unittest.TestCase):
    base: ClassVar[dict] = {"f": "one\n", "g": None}
    A: ClassVar[dict] = {"f": "two\n"}
    B: ClassVar[dict] = {"f": "three\n", "g": "new\n"}

    def run_m(self, cur, handed=("a", "b"), a=None, b=None):
        return match(
            self.base, self.A if a is None else a, self.B if b is None else b, cur, list(handed)
        )

    def test_a(self):
        self.assertEqual(self.run_m({"f": "two\n", "g": None}), "a")

    def test_b(self):
        self.assertEqual(self.run_m({"f": "three\n", "g": "new\n"}), "b")

    def test_crlf(self):
        self.assertEqual(self.run_m({"f": "two\r\n", "g": None}), "a")

    def test_unchanged(self):
        self.assertEqual(self.run_m({"f": "one\r\n", "g": None}), "unchanged")

    def test_unmatched(self):
        self.assertEqual(self.run_m({"f": "zzz\n", "g": None}), "unmatched")

    def test_scope_mismatch(self):
        self.assertEqual(self.run_m({"f": "two\n"}), "unmatched")
        self.assertEqual(self.run_m({"f": "two\n", "g": None, "h": "x"}), "unmatched")

    def test_shared_input_is_not_a_write_even_if_echoed_by_one_proposal(self):
        current = {"f": "two\n", "g": "another task\n"}
        self.assertEqual(self.run_m(current, b={"f": "three\n", "g": None}), "a")
        self.assertEqual(self.run_m(current, handed=["a"]), "a")
        # A proposed change to g from either visible arm makes g part of the edit.
        self.assertEqual(self.run_m(current), "unmatched")
        self.assertEqual(self.run_m({"f": "one\n", "g": "other"}, handed=["a"]), "unchanged")

    def test_same(self):
        self.assertEqual(
            match(self.base, {"f": "x\n"}, {"f": "x\r\n"}, {"f": "x\n", "g": None}, ["a", "b"]),
            "same",
        )

    def test_subset_excludes_unoffered(self):
        self.assertEqual(self.run_m({"f": "three\n", "g": "new\n"}, handed=["a"]), "unmatched")
        self.assertEqual(
            match(self.base, {"f": "x\n"}, {"f": "x\n"}, {"f": "x\n", "g": None}, ["b"]), "b"
        )
        self.assertEqual(self.run_m({"f": "two\n", "g": None}, handed=[]), "unmatched")

    def test_noop_excluded(self):
        self.assertEqual(self.run_m({"f": "one\n", "g": None}, a={"f": "one\r\n"}), "unchanged")
        self.assertEqual(self.run_m({"f": "three\n", "g": "new\n"}, a={"f": "one\n"}), "b")

    def test_deletion(self):
        self.assertEqual(match({"f": "x"}, {"f": None}, {}, {"f": None}, ["a", "b"]), "a")
