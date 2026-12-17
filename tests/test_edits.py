import unittest

from shadowgauge.edits import MAX_BYTES, MAX_EDITS, validate_edits


def e(path, before, after):
    return {"path": path, "before": before, "after": after}


class ValidateEditsTests(unittest.TestCase):
    def bad(self, files, edits, targets):
        with self.assertRaises(ValueError) as cm:
            validate_edits(files, edits, targets)
        self.assertEqual(str(cm.exception), "invalid edits")

    def test_anchor_must_be_unique(self):
        self.bad({"a": "x=1\nx=1\n"}, [e("a", "x=1", "x=2")], ["a"])
        out = validate_edits({"a": "x=1\ny=1\n"}, [e("a", "x=1", "x=2")], ["a"])
        self.assertEqual(out, {"a": "x=2\ny=1\n"})

    def test_overlap_and_self_overlap(self):
        self.bad({"a": "abc"}, [e("a", "ab", "X"), e("a", "bc", "Y")], ["a"])
        self.bad({"a": "abc"}, [e("a", "abc", "X"), e("a", "b", "Y")], ["a"])
        self.bad({"a": "abc"}, [e("a", "b", "X"), e("a", "b", "Y")], ["a"])

    def test_multiple_edits_use_original_positions(self):
        files = {"a": "one two three"}
        edits = [e("a", "three", "3"), e("a", "one", "1")]
        self.assertEqual(validate_edits(files, edits, ["a"]), {"a": "1 two 3"})
        # anchors are matched in the original, not in earlier replacements
        out = validate_edits({"a": "a b"}, [e("a", "a", "b"), e("a", "b", "c")], ["a"])
        self.assertEqual(out, {"a": "b c"})

    def test_new_path_allowed(self):
        out = validate_edits({"n.py": None}, [e("n.py", "", "hi")], ["n.py"])
        self.assertEqual(out, {"n.py": "hi"})
        self.bad({"n.py": None}, [e("n.py", "", "a"), e("n.py", "", "b")], ["n.py"])
        self.bad({"a": "text"}, [e("a", "", "x")], ["a"])

    def test_invalid_keys_and_types(self):
        f = {"a": "x"}
        self.bad(f, [{"path": "a", "before": "x"}], ["a"])
        self.bad(f, [dict(e("a", "x", "y"), extra=1)], ["a"])
        self.bad(f, ["nope"], ["a"])
        self.bad(f, [e("a", 1, "y")], ["a"])
        self.bad(f, {}, ["a"])
        self.bad(f, [e("a", "x", "y")], "a")

    def test_empty_edits_advisory(self):
        self.assertEqual(validate_edits({"a": "x"}, [], ["a"]), {})

    def test_path_injection(self):
        f = {"a": "x", "../etc/passwd": "root"}
        self.bad(f, [e("../etc/passwd", "root", "pwn")], ["a"])
        self.bad(f, [e("../x", "", "pwn")], ["../x"])
        self.bad({"a\x00b": "x", "a": "x"}, [e("a\x00b", "x", "y")], ["a\x00b"])

    def test_unsafe_path_even_when_listed(self):
        for name in ("../a", "/a", "a/./b", "c:a", "a//b", "x\\y", "a\x7fb", "a\nb"):
            self.bad({name: "x"}, [e(name, "x", "y")], [name])
        name = "lib/子目录/测试.py"
        self.assertEqual(validate_edits({name: "a"}, [e(name, "a", "b")], [name]), {name: "b"})

    def test_stale_anchor(self):
        self.bad({"a": "hello"}, [e("a", "gone", "x")], ["a"])

    def test_nul_rejected(self):
        f = {"a": "x"}
        self.bad(f, [e("a", "x\x00", "y")], ["a"])
        self.bad(f, [e("a", "x", "y\x00")], ["a"])
        self.bad({"a": "x\x00"}, [e("a", "x", "y")], ["a"])

    def test_crlf_normalization(self):
        f = {"a": "l1\r\nl2\r\n"}
        self.assertEqual(validate_edits(f, [e("a", "l1\nl2", "x")], ["a"]), {"a": "x\n"})
        out = validate_edits(f, [e("a", "l1\r\n", "z\r\n")], ["a"])
        self.assertEqual(out, {"a": "z\nl2\n"})

    def test_total_budget(self):
        f = {"a": "a"}
        self.bad(f, [e("a", "a", "b")] * (MAX_EDITS + 1), ["a"])
        self.bad(f, [e("a", "a", "x" * MAX_BYTES)], ["a"])

    def test_noop_and_whole_file_delete_rejected(self):
        self.bad({"a": "x"}, [e("a", "x", "x")], ["a"])
        self.bad({"a": "x"}, [e("a", "x", "")], ["a"])


if __name__ == "__main__":
    unittest.main()
