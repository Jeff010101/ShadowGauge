import pathlib
import tempfile
import unittest

from shadowgauge.shadow_trace import NativeTrace


class NativeTraceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.base = {"a.py": "x = 1\ny = 2\n", "secret.env": "TOKEN=SECRET123\n", "gone.py": None}
        self.t = NativeTrace(self.root, dict(self.base))

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, cid, name, **args):
        self.t.feed(
            "tool.execution_start", {"toolCallId": cid, "toolName": name, "arguments": args}
        )

    def done(self, cid, ok=True):
        self.t.feed("tool.execution_complete", {"toolCallId": cid, "success": ok})

    def p(self, rel):
        return str(self.root / rel)

    def test_edit_success(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="x = 1", new_str="x = 9")
        self.done("1")
        self.assertEqual(set(self.t.files), {"a.py"})
        self.assertIn("x = 9", self.t.files["a.py"])
        self.assertFalse(self.t.uncertain)
        self.assertFalse(self.t.shell)

    def test_create_success(self):
        self.start("c", "create", path=self.p("gone.py"), file_text="new\n")
        self.done("c")
        self.assertEqual(self.t.files.get("gone.py"), "new\n")

    def test_failed_call_not_applied(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="x = 1", new_str="x = 9")
        self.done("1", ok=False)
        self.assertEqual(dict(self.t.files), {})

    def test_unmatched_old_str_uncertain(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="nope", new_str="z")
        self.done("1")
        self.assertTrue(self.t.uncertain)

    def test_overlapping_edits_in_order(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="x = 1", new_str="x = 5")
        self.done("1")
        self.start("2", "edit", path=self.p("a.py"), old_str="x = 5", new_str="x = 6")
        self.done("2")
        self.assertEqual(self.t.files["a.py"], "x = 6\ny = 2\n")

    def test_completion_keyed_by_id(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="x = 1", new_str="x = 7")
        self.start("2", "edit", path=self.p("a.py"), old_str="y = 2", new_str="y = 8")
        self.done("2", ok=False)
        self.done("1")
        self.assertEqual(self.t.files["a.py"], "x = 7\ny = 2\n")

    def test_independent_instances(self):
        other = NativeTrace(self.root, dict(self.base))
        self.start("1", "create", path=self.p("n.py"), file_text="q")
        self.done("1")
        self.assertEqual(dict(other.files), {})
        self.assertFalse(other.shell)

    def test_shell_flag(self):
        self.start("s", "bash", command="ls")
        self.done("s")
        self.assertTrue(self.t.shell)

    def test_malformed_input_does_not_raise(self):
        for kind, data in [
            ("tool.execution_start", None),
            ("tool.execution_start", {}),
            ("tool.execution_start", {"toolCallId": "m", "toolName": "edit", "arguments": "bad"}),
            ("tool.execution_complete", {"toolCallId": "unknown", "success": True}),
            ("weird", 42),
            (None, None),
        ]:
            self.t.feed(kind, data)
        self.done("m")
        self.assertEqual(dict(self.t.files), {})

    def test_no_disk_writes(self):
        self.start("1", "create", path=self.p("made.py"), file_text="hi")
        self.done("1")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_no_secrets_leak(self):
        self.start("1", "edit", path=self.p("a.py"), old_str="x = 1", new_str="x = 2")
        self.done("1")
        self.assertNotIn("secret.env", self.t.files)
        self.assertNotIn("SECRET123", repr(dict(self.t.files)) + str(self.t.answer))

    def test_answer_is_text(self):
        self.assertIsInstance(self.t.answer, str)


if __name__ == "__main__":
    unittest.main()
