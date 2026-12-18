import unittest

from shadowgauge.adaptive import _milestone


def res(code):
    return {"toolTelemetry": {"metrics": {"exit_code": code}}}


class MilestoneTests(unittest.TestCase):
    def test_failed_validation_int_and_float(self):
        for tool in ("bash", "powershell"):
            for code in (1, -1, 2.0):
                with self.subTest(tool=tool, code=code):
                    out = _milestone(tool, {"command": "python -m pytest -q"}, res(code))
                    self.assertEqual(out, "after_failure")

    def test_zero_exit_code_is_not_a_failure(self):
        for code in (0, 0.0):
            self.assertIsNone(_milestone("bash", {"command": "pytest"}, res(code)))

    def test_malformed_exit_codes(self):
        for code in ("1", None, True, False, 0.5, float("nan"), float("inf"), [1], {"a": 1}):
            with self.subTest(code=code):
                self.assertIsNone(_milestone("bash", {"command": "pytest"}, res(code)))
        for result in ({}, {"toolTelemetry": None}, {"toolTelemetry": {"metrics": None}}):
            self.assertIsNone(_milestone("bash", {"command": "pytest"}, result))

    def test_unrelated_or_unsafe_commands(self):
        for cmd in (
            "ls -la",
            "echo pytest",
            "pytest; rm x",
            "pytest | cat",
            "pytest > out",
            "pytest $X",
            5,
            None,
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(_milestone("bash", {"command": cmd}, res(1)))
        self.assertIsNone(_milestone("bash", {}, res(1)))

    def test_non_command_hooks(self):
        for name in ("view", "grep", "glob", None):
            with self.subTest(name=name):
                self.assertIsNone(_milestone(name, {"command": "pytest"}, res(1)))

    def test_edit_events(self):
        for name in ("edit", "create", "apply_patch", "str_replace_editor"):
            with self.subTest(name=name):
                self.assertEqual(_milestone(name, {}, {}), "after_edit")


if __name__ == "__main__":
    unittest.main()
