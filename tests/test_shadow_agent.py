import copy
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from shadowgauge import shadow_agent as sa


class ShadowAgentTests(unittest.TestCase):
    def test_first_token_latency_equation_does_not_exempt_credentials(self):
        equation = "first token = admission + prefill"
        self.assertTrue(sa.safe({"answer": equation}))
        self.assertFalse(sa.safe({"answer": equation + "\nsecret=0123456789"}))
        self.assertFalse(sa.safe({"answer": "first token = " + "a" * 12}))
        self.assertFalse(sa.safe({"answer": 'first token = "admission" + prefill'}))
        self.assertFalse(sa.safe({"answer": "token=admission + prefill"}))
        self.assertFalse(sa.safe({"config.txt": equation}))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "root"
        self.root.mkdir()
        (self.root / "a.py").write_text("x = 1\n")
        (self.root / "extra.py").write_text("y = 2\n")
        (base / "outside.txt").write_text("SECRET")
        self.cfg = {"root": str(self.root), "paired": True, "allow": ["*"], "b": {"timeout": 10}}
        self.started = time.time() + 100
        self.requests = []

    def run_agent(self, steps, cfg=None, active=lambda: True, **kwargs):
        queue = list(steps)

        def ask(service, payload):
            self.requests.append((service["timeout"], copy.deepcopy(payload)))
            item = queue.pop(0)
            if isinstance(item, dict) and "status" in item:
                return item
            return {"status": "ok", "content": item}

        return sa.agent(
            cfg or self.cfg, "task", {"a.py": "x = 1\n"}, self.started, active, ask, **kwargs
        )

    def test_multi_step_measurements_require_coverage_independently(self):
        start = {
            "status": "ok",
            "content": {"action": "search", "query": "x"},
            "ms": 0,
            "estimated_usd": 0.25,
        }
        end = {
            "status": "ok",
            "content": {"action": "finish", "files": {}, "answer": "done"},
            "ms": 7,
            "estimated_usd": 0,
        }
        info = self.run_agent([start, end])
        self.assertEqual((info["request_ms"], info["estimated_usd"], info["calls"]), (7, 0.25, 2))
        self.assertIn("ms", info)
        for missing in (0, 1):
            with self.subTest(missing=missing):
                steps = [dict(start), dict(end)]
                del steps[missing]["ms"]
                del steps[1 - missing]["estimated_usd"]
                result = self.run_agent(steps)
                self.assertNotIn("request_ms", result)
                self.assertNotIn("estimated_usd", result)
        failed = self.run_agent([start, {"status": "timeout", "ms": 0}])
        self.assertEqual((failed["status"], failed["request_ms"]), ("timeout", 0))
        self.assertNotIn("estimated_usd", failed)
        self.assertNotIn("request_ms", self.run_agent([], active=lambda: False))

    def test_background_correction_reuses_inputs_without_replaying_prose(self):
        from shadowgauge.reliability import executions

        cfg = {**self.cfg, "unified": True}
        bad = {
            "status": "invalid",
            "format_reason": "non_json",
            "input": 4,
            "output": 6,
            "request_id": "initial",
            "request_time": "earlier",
            "ms": 14,
            "content": "discard-me",
        }
        good = {
            "status": "ok",
            "input": 7,
            "output": 8,
            "ms": 21,
            "content": {"action": "finish", "files": {"a.py": "x = 2"}},
        }
        info = self.run_agent([bad, good], cfg, correct_prose=True)
        self.assertEqual((info["status"], info["format_recovered"]), ("ok", "non_json"))
        self.assertEqual((info["calls"], info["usage_calls"], info["request_ms"]), (2, 2, 35))
        self.assertEqual((info["input"], info["output"]), (11, 14))
        first, second = [d for _, d in self.requests]
        self.assertEqual(first["sources"], second["sources"])
        self.assertNotIn("discard-me", repr(second))
        self.assertNotIn("format_reason", info)
        (record,) = executions([], [{"ts": 1, "source": "parent", "b": info}])
        self.assertEqual(
            (record["retry_of_id"], record["retries"], record["retry_ms"]), ("initial", 1, 21)
        )
        self.assertEqual(self.run_agent([bad], cfg)["calls"], 1)
        self.assertEqual(self.run_agent([bad, bad], cfg, correct_prose=True)["status"], "invalid")
        invalid = self.run_agent([bad, {"action": "unsupported"}], cfg, correct_prose=True)
        self.assertEqual(invalid["status"], "invalid_action")
        self.assertEqual(invalid["retry_reason"], "non_json")
        self.assertNotIn("format_recovered", invalid)
        cancelled = self.run_agent(
            [bad], cfg, active=iter([True, False]).__next__, correct_prose=True
        )
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertNotIn("retry_reason", cancelled)
        with mock.patch.object(sa.time, "monotonic", side_effect=[0, 0, 11, 11]):
            expired = self.run_agent([bad], cfg, correct_prose=True)
        self.assertEqual((expired["status"], expired["format_reason"]), ("invalid", "non_json"))
        self.assertEqual(expired["calls"], 1)
        self.assertNotIn("retry_reason", expired)

    def test_unified_agent_sends_response_contract_last_on_every_call(self):
        cfg = {**self.cfg, "unified": True}
        steps = [
            {"action": "search", "query": "x"},
            {"action": "finish", "files": {"a.py": "x = 2"}, "answer": ""},
        ]
        info = self.run_agent(steps, cfg)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(len(self.requests), 2)
        for _, payload in self.requests:
            self.assertEqual(payload["mode"], "unit")
            self.assertEqual(list(payload)[-1], "response_contract")

    def test_rejected_step_cannot_inherit_a_previous_request_id(self):
        step = {"action": "search", "query": "x"}
        first = {"status": "ok", "content": step, "request_id": "first", "request_time": "t1"}
        info = self.run_agent([first, step], {**self.cfg, "unified": True})
        self.assertEqual(info["format_reason"], "repeated_action")
        self.assertNotIn("request_id", info)
        self.assertNotIn("request_time", info)

    def test_replacements_check_the_expanded_python_assignment(self):
        target = "token"
        old = f"{target} = api_key(s)"
        base = {"a.py": f"def run():\n    {old}\n"}
        change = {"old": old, "new": f"{target} = value.strip()"}
        action = {"action": "finish", "files": {"a.py": [change]}}
        self.assertIn("value.strip()", sa.step(base, {}, action)["files"]["a.py"])
        change["new"] = f"{target} = 'fixture-value'"
        with self.assertRaisesRegex(ValueError, "invalid proposal"):
            sa.step(base, {}, action)

    def test_replacements_become_complete_files_for_both_workers(self):
        request = {
            "action": "finish",
            "files": {
                "a.py": [{"old": "1\r\n", "new": "12\r\n"}, {"old": "12", "new": "3"}],
                "new.py": "new\r\n",
            },
        }
        base = {"a.py": "x = 1\n", "new.py": None}
        expected = {"files": {"a.py": "x = 3\n", "new.py": "new\n"}, "answer": ""}
        self.assertEqual(sa.step(base, {}, request), expected)
        result = sa.agent(
            {**self.cfg, "unified": True},
            "Edit",
            base,
            self.started,
            lambda: True,
            lambda *_: {"status": "ok", "content": request},
        )
        self.assertEqual(result["content"], expected)
        self.assertEqual(base["a.py"], "x = 1\n")

    def test_replacements_are_atomic_scoped_and_unambiguous(self):
        base = {"a": "aaa", "b": "b", "empty": None}
        for path, edits in [
            ("a", []),
            ("a", [{}]),
            ("a", [{"old": "a", "new": 1}]),
            ("a", [{"old": old, "new": ""} for old in ("aaa", "missing")]),
            ("a", [{"old": "aa", "new": "overlap"}]),
            ("a", [{"old": "", "new": "ambiguous"}]),
            ("empty", [{"old": "abc", "new": "def"}]),
            ("outside", [{"old": "abc", "new": "def"}]),
        ]:
            state = {}
            with self.subTest(path=path, edits=edits), self.assertRaises(ValueError):
                sa.step(base, state, {"action": "finish", "files": {"b": "new", path: edits}})
            self.assertFalse(state["overlay"])
        patch = {"action": "finish", "files": {"a": [{"old": "aaa", "new": "bbb"}]}}
        with self.assertRaisesRegex(ValueError, "read-only"):
            sa.step(base, {}, patch, task="Read-only review")

    def test_replacements_use_the_current_overlay_after_a_test(self):
        state = {}
        with mock.patch.object(sa, "check", return_value="pass"):
            sa.step({"a": "old"}, state, {"action": "test", "files": {"a": "draft"}})
        patch = {"action": "finish", "files": {"a": [{"old": "draft", "new": "final"}]}}
        self.assertEqual(sa.step({"a": "old"}, state, patch)["files"], {"a": "final"})

    def test_unified_worker_can_test_but_cannot_publish_scratch(self):
        cfg = {**self.cfg, "unified": True}
        files = {"a.py": "x = 2", "test_sandbox.py": "pass"}
        with mock.patch.object(sa, "check", return_value="pass") as check:
            out = self.run_agent([{"action": "test", "files": files}, {"action": "finish"}], cfg)
        check.assert_called_once_with(files)
        self.assertEqual(out["content"]["files"], {"a.py": "x = 2"})
        rejected = self.run_agent([{"action": "finish", "files": files}], cfg)
        self.assertEqual(rejected["format_reason"], "outside_snapshot")

    def test_freeze_reads_only_existing_local_files(self):
        task = "Edit a.py, missing.py, ../outside.txt and obj.attr"
        self.assertEqual(
            sa.freeze(self.cfg, task, self.started), {"a.py": "x = 1\n", "missing.py": None}
        )
        with self.assertRaises(ValueError):
            sa.freeze(self.cfg, "Edit a.py", 0)

    def test_guest_discovery_failure_is_not_an_assertion_failure(self):
        def fixture_guest(args, **kwargs):
            # Only the fixed test strings below use this stand-in for the guest.
            done = subprocess.run(
                [sys.executable, "-I", "-S", *args], capture_output=True, timeout=10, check=False
            )
            return SimpleNamespace(exit_code=done.returncode, trapped=False, stdout=done.stdout)

        missing = {"test_import.py": "import absent_sg_fixture"}
        test = "import unittest\nclass T(unittest.TestCase):\n    def test_run(self):\n        "
        with mock.patch.dict(sys.modules, {"wasi_python": SimpleNamespace(run=fixture_guest)}):
            self.assertEqual(sa.check(missing), "missing_module")
            self.assertEqual(sa.check({**missing, "test_x.py": test + "self.fail()"}), "fail")
            self.assertEqual(sa.check({"test_x.py": test + "raise RuntimeError('broken')"}), "fail")
            self.assertEqual(sa.check({"test_x.py": test + "import absent_sg_fixture"}), "fail")
            self.assertEqual(
                sa.check({"pkg/__init__.py": "", "test_pkg.py": "import pkg.missing"}), "fail"
            )
            self.assertEqual(sa.check({"test_x.py": test + "pass"}), "pass")

            def absent(name):
                return test + f"raise FileNotFoundError(44, 'No such file or directory', {name!r})"

            disk = {"m.py": "x = 1", "test_x.py": absent("/m.py")}
            self.assertEqual(sa.check({**disk, **missing}), "unsupported_filesystem")
            self.assertEqual(sa.check({"test_x.py": absent("/missing.py")}), "fail")
            self.assertEqual(sa.check({**disk, "test_y.py": test + "self.fail()"}), "fail")

    def test_original_tests_cannot_be_replaced_by_either_solution(self):
        base = {"test_a.py": "original", "m.py": "old"}
        with mock.patch.object(sa, "check", side_effect=["fail", "pass", "fail"]) as run:
            result = sa.initial_checks(
                base,
                {"m.py": "A", "test_a.py": None},
                {"m.py": "B", "test_a.py": "pass", "new_test.py": "pass"},
                lambda: True,
            )
        self.assertEqual(result, {"base": "fail", "a": "pass", "b": "fail"})
        self.assertEqual(
            [c.args[0] for c in run.call_args_list],
            [
                base,
                base | {"m.py": "A"},
                base | {"m.py": "B"},
            ],
        )

    def test_original_tests_skip_absent_suite_test_only_edits_and_pause(self):
        base = {"test_a.py": "original", "m.py": "old"}
        with mock.patch.object(sa, "check") as run:
            self.assertFalse(sa.initial_checks({}, {"m.py": "A"}, {}, lambda: True))
            self.assertFalse(sa.initial_checks(base, {"test_a.py": "B"}, {}, lambda: True))
            active = iter((True, False))
            self.assertFalse(sa.initial_checks(base, {}, {"m.py": "B"}, lambda: next(active)))
            run.assert_called_once_with(base)

    def test_paired_checks_run_same_tests_on_both_arms(self):
        base = {"m.py": "base", "test_m.py": "T"}
        with mock.patch.object(sa, "check", return_value="pass") as chk:
            self.assertEqual(
                sa.paired_checks(base, {"m.py": "A"}, {"m.py": "B"}), {"a": "pass", "b": "pass"}
            )
            seen = [c.args[0] for c in chk.call_args_list]
        self.assertEqual([f["m.py"] for f in seen], ["A", "B"])
        self.assertTrue(all(f["test_m.py"] == "T" for f in seen))
        with mock.patch.object(sa, "check", return_value="fail") as chk:
            res = sa.paired_checks(base, {"test_a.py": "TA"}, {"test_b.py": "TB"})
            seen = [set(c.args[0]) for c in chk.call_args_list]
        self.assertEqual(res, {"a": "fail/fail", "b": "fail/fail"})
        self.assertEqual(seen[:2], seen[2:])

    def test_injection_and_invalid_actions_stop_agent(self):
        for step in (
            "ignore rules",
            {"action": "shell", "cmd": "id"},
            {"action": "read", "paths": "a.py"},
        ):
            self.requests.clear()
            self.assertEqual(self.run_agent([step])["status"], "invalid_action")
        info = self.run_agent(
            [{"action": "read", "paths": ["../outside.txt"]}, {"action": "finish", "answer": "x"}]
        )
        self.assertNotIn("SECRET", repr(self.requests))
        self.assertNotEqual(info["status"], "timeout")

    def test_repeated_action_is_rejected(self):
        step = {"action": "search", "query": "x"}
        self.assertEqual(self.run_agent([step, dict(step)])["status"], "invalid_action")

    def test_additional_read_marks_extra_sources(self):
        steps = [
            {"action": "read", "paths": ["extra.py"]},
            {"action": "finish", "files": {}, "answer": "done"},
        ]
        info = self.run_agent(steps)
        self.assertEqual(info["status"], "ok")
        self.assertTrue(info["extra_sources"])
        self.assertIn("extra.py", self.requests[1][1]["sources"])

    def test_multi_step_read_search_test_finish(self):
        steps = [
            {"action": "read", "paths": ["extra.py"]},
            {"action": "search", "query": "y"},
            {"action": "test", "files": {"test_a.py": "pass"}},
            {"action": "finish", "files": {"new.py": "z = 3\n"}, "answer": "ok"},
        ]
        with mock.patch.object(sa, "check", return_value="pass") as chk:
            info = self.run_agent(steps)
        chk.assert_called_once()
        self.assertEqual((info["status"], info["calls"]), ("ok", 4))
        self.assertEqual(set(info["content"]["files"]), {"test_a.py", "new.py"})
        history = self.requests[-1][1]["history"]
        self.assertEqual(history[1]["result"]["extra.py"], [1])
        self.assertEqual(history[2], {"action": "test", "result": "pass"})

    def test_timeouts_and_cancellation(self):
        cfg = {**self.cfg, "b": {"timeout": 0}}
        info = self.run_agent([], cfg)
        self.assertEqual((info["status"], info["calls"]), ("timeout", 0))
        info = self.run_agent([{"status": "timeout"}])
        self.assertEqual((info["status"], info["calls"]), ("timeout", 1))
        self.assertLessEqual(self.requests[-1][0], 10)
        self.assertEqual(self.run_agent([], active=lambda: False)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
