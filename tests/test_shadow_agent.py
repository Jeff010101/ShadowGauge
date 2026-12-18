import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowgauge import shadow_agent as sa


class ShadowAgentTests(unittest.TestCase):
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

    def run_agent(self, steps, cfg=None, active=lambda: True):
        queue = list(steps)

        def ask(service, payload):
            self.requests.append((service["timeout"], copy.deepcopy(payload)))
            item = queue.pop(0)
            if isinstance(item, dict) and "status" in item:
                return item
            return {"status": "ok", "content": item}

        return sa.agent(cfg or self.cfg, "task", {"a.py": "x = 1\n"}, self.started, active, ask)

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

    def test_freeze_reads_only_existing_local_files(self):
        task = "Edit a.py, missing.py, ../outside.txt and obj.attr"
        self.assertEqual(
            sa.freeze(self.cfg, task, self.started), {"a.py": "x = 1\n", "missing.py": None}
        )
        with self.assertRaises(ValueError):
            sa.freeze(self.cfg, "Edit a.py", 0)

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
