import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from shadowgauge import indexer, pilot

PLAN = "了解之前的讨论，先把 cache extension 的设计调研和开发目标梳理清楚"
IMPL = "按设计实现 cache 节点并补测试"
FILES = {
    "docs/architecture/overview.md": "# Cache extension design\n设计 调研 开发目标 cache extension architecture\n",
    "src/contracts/cache.py": 'class CacheExtension:\n    """cache extension contract 设计"""\n',
    "media/demo.zh.vtt": "WEBVTT\n\n00:00.000 --> 00:01.000\n讨论 之前 设计 调研 开发 目标 梳理 清楚\n",
    "package.json": json.dumps({"name": "demo", "description": "开发 目标 讨论"}),
    "package-lock.json": json.dumps({"name": "demo", "note": "之前 讨论 调研 梳理"}),
}


@unittest.skipUnless(shutil.which("git"), "git required")
class SelectAndCategoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.cache = Path(self.tmp.name) / "cache"
        self.cache.mkdir()
        for name, text in FILES.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        self.cfg = {"root": str(self.root), "allow": ["*"], "max_source_bytes": 64000}

    def tearDown(self):
        self.tmp.cleanup()

    def select(self, prompt, stats=None):
        return indexer.select(self.cfg, prompt, folder=str(self.cache), stats=stats)

    def test_planning_prompt_is_research(self):
        self.assertEqual(pilot.category(PLAN), "research")

    def test_docs_and_contract_rank_above_noise(self):
        order = list(self.select(PLAN))
        for want in ("docs/architecture/overview.md", "src/contracts/cache.py"):
            self.assertIn(want, order)
        self.assertEqual(len(order), 2)

    def test_explicit_name_still_selected(self):
        result = self.select("请调研 demo.zh.vtt 里的字幕设计")
        self.assertEqual(next(iter(result)), "media/demo.zh.vtt")
        result = self.select("设计 cache 的打包策略，先看 package.json")
        self.assertEqual(next(iter(result)), "package.json")

    def test_implementation_overrides_planning(self):
        self.assertEqual(pilot.category(IMPL), "implement")
        self.assertEqual(pilot.category(PLAN + "，然后" + IMPL), "implement")
        self.assertEqual(pilot.category("Implement design tokens"), "implement")
        self.assertEqual(pilot.category("Update architecture docs"), "implement")
        self.assertEqual(pilot.category("为设计模式补测试"), "test")
        self.assertEqual(pilot.category("review architecture"), "review")
        self.assertEqual(pilot.category("先调研 cache 支持哪些功能，暂时不要写代码"), "research")

    def test_explicit_work_after_design_is_not_lost(self):
        for prompt in (
            "请按设计开发 cache 功能",
            "基于现有架构开发 cache 扩展",
            "补充设计文档",
            "先讨论再实现 cache 设计",
            "Discuss and implement the cache design",
            "Develop a plugin according to the approved design",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(pilot.category(prompt), "implement")
        self.assertEqual(pilot.category("设计和开发工作，先调研架构并明确开发目标"), "research")
        self.assertEqual(pilot.category("Design a change to support Redis"), "research")

    def test_file_scope_respected(self):
        self.cfg["allow"] = ["docs/*"]
        self.assertEqual(set(self.select(PLAN)), {"docs/architecture/overview.md"})

    def test_warm_cache_before_planning(self):
        self.select("cache extension")
        stats = {}
        result = self.select(PLAN, stats=stats)
        self.assertGreater(stats.get("cache_hits", 0), 0)
        self.assertIn("docs/architecture/overview.md", result)


if __name__ == "__main__":
    unittest.main()
