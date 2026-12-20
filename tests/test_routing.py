import unittest

from shadowgauge.intent import category
from shadowgauge.routing import plan, units

D = {"src/a.py": "a", "tests/test_a.py": "t", "README.md": "d"}


class RoutingTest(unittest.TestCase):
    def test_disjoint_english(self):
        w = plan("implement", "Add feature and add tests", D, 2)
        self.assertEqual([x[0] for x in w], ["implement", "test"])
        self.assertEqual(w[0][2], ["src/a.py"])
        self.assertEqual(w[1][2], ["tests/test_a.py"])
        self.assertFalse(set(w[0][2]) & set(w[1][2]))

    def test_disjoint_chinese_with_docs(self):
        w = plan("implement", "实现功能，更新文档并添加测试", D, 2)
        self.assertEqual(len(w), 2)
        self.assertEqual(w[0][2], ["src/a.py", "README.md"])
        self.assertEqual(w[1][2], ["tests/test_a.py"])

    def test_debug_splits_without_test_word(self):
        self.assertEqual(len(plan("debug", "crash on start", D, 2)), 2)

    def test_single_budget(self):
        w = plan("implement", "Add feature and add tests", D, 1)
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0][2], ["src/a.py", "tests/test_a.py"])

    def test_no_tests_english(self):
        w = plan("implement", "Add feature, no tests", D, 2)
        self.assertEqual(w, [("implement", "", ["src/a.py"])])

    def test_no_tests_chinese(self):
        w = plan("implement", "实现功能，不要写测试", D, 2)
        self.assertEqual(w, [("implement", "", ["src/a.py"])])

    def test_read_only(self):
        for kind in ("review", "research"):
            self.assertEqual(plan(kind, "add tests 添加测试", D, 2), [(kind, "", [])])

    def test_units_sources_disjoint(self):
        u = list(units("implement", "实现并添加测试", D, 2))
        self.assertEqual(len(u), 2)
        self.assertNotIn("tests/test_a.py", u[0][2])
        self.assertIn("tests/test_a.py", u[1][2])
        self.assertEqual(u[1][3], ["tests/test_a.py"])

    def test_design_separates_sources_without_edit_targets(self):
        work = list(units("research", "先调研设计方案", D, 2))
        self.assertEqual([x[3] for x in work], [[], []])
        self.assertEqual(list(work[0][2]), ["README.md"])
        self.assertEqual(set(work[1][2]), {"src/a.py", "tests/test_a.py"})

    def test_improve_a_file_vs_discuss_improvements(self):
        self.assertEqual(
            category("Improve the scorer in src/score.py. Only edit src/score.py."), "implement"
        )
        self.assertEqual(category("Discuss the design to improve the scorer"), "research")
        self.assertEqual(category("Explain how to improve the scorer"), "research")

    def test_test_only_vs_implementation_and_tests(self):
        self.assertEqual(category("Add a parser and regression tests"), "implement")
        self.assertEqual(category("Add regression tests for the parser"), "test")
        self.assertEqual(category("请只写测试，覆盖实现中的异常"), "test")
        self.assertEqual(category("Only add tests covering a bug"), "test")

    def test_units_single(self):
        u = list(units("review", "check", D, 3))
        self.assertEqual(u, [("review", "", D, [])])


if __name__ == "__main__":
    unittest.main()
